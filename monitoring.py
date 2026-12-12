"""Operational measurements committed with ticket changes, without customer text."""
import json
import math
import time
from contextvars import ContextVar
from collections import Counter

from support_tools import SERVICES

# One model instance may serve concurrent requests. Keep usage local to this call.
_current_call = ContextVar("model_call", default=None)


def call_model(ticket, stage, function, *args):
    started = time.perf_counter()
    call = {"stage": stage, "outcome": "error"}
    token = _current_call.set(call)
    try:
        result = function(*args)
        call["outcome"] = "ok"
        return result
    finally:
        _current_call.reset(token)
        call["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        ticket.get("model_calls", []).append(call)


def record_usage(model, inputs, outputs):
    call = _current_call.get()
    if call is None:
        return
    call["model"] = model
    if all(type(n) is int and n >= 0 for n in (inputs, outputs)):
        call.update(input_tokens=inputs, output_tokens=outputs)


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS route_totals (
        source TEXT NOT NULL, requested TEXT NOT NULL, actual TEXT NOT NULL,
        runs BIGINT NOT NULL, calls BIGINT NOT NULL, unmetered BIGINT NOT NULL,
        input_tokens BIGINT NOT NULL, output_tokens BIGINT NOT NULL,
        PRIMARY KEY(source,requested,actual))""",
    """CREATE TABLE IF NOT EXISTS ticket_state (
        ticket_id TEXT PRIMARY KEY REFERENCES tickets(id), service TEXT NOT NULL, status TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS measurements (
        ticket_id TEXT NOT NULL REFERENCES tickets(id), version INTEGER NOT NULL,
        observed_at TEXT NOT NULL, mode TEXT NOT NULL, component TEXT NOT NULL,
        outcome TEXT NOT NULL, latency_ms REAL NOT NULL, PRIMARY KEY(ticket_id, version, component))""",
    "CREATE INDEX IF NOT EXISTS recent_measurements ON measurements(observed_at)",
]
STATUSES = ("investigating", "waiting_approval", "waiting_customer", "manual", "assigned", "linked", "error")


def record_route(execute, event, source):
    calls = event.get("model_calls", [])
    execute("""INSERT INTO route_totals VALUES (?,?,?,1,?,?,?,?)
               ON CONFLICT(source,requested,actual) DO UPDATE SET
               runs=route_totals.runs+1, calls=route_totals.calls+excluded.calls,
               unmetered=route_totals.unmetered+excluded.unmetered,
               input_tokens=route_totals.input_tokens+excluded.input_tokens,
               output_tokens=route_totals.output_tokens+excluded.output_tokens""",
            (source, event["requested_mode"], event["mode"], len(calls),
             sum("input_tokens" not in c for c in calls),
             sum(c.get("input_tokens", 0) for c in calls), sum(c.get("output_tokens", 0) for c in calls)))


def record(execute, ticket):
    execute("""INSERT INTO ticket_state VALUES (?,?,?) ON CONFLICT(ticket_id)
               DO UPDATE SET service=excluded.service, status=excluded.status""",
            (ticket["id"], ticket["service"], ticket["status"]))
    if not ticket["events"]:
        return
    event = ticket["events"][-1]
    if event["action"] != "investigated":
        return

    record_route(execute, event, "ticket")

    def observe(name, outcome, duration):
        execute("INSERT INTO measurements VALUES (?,?,?,?,?,?,?)",
                (ticket["id"], ticket["version"], event["at"], event["mode"], name, outcome, duration))

    observe("investigation", "error" if event["status"] == "error" else "ok", event["latency_ms"])
    for index, call in enumerate(event.get("model_calls", [])):
        observe(f"llm_{call['stage']}_{index}", call["outcome"], call["latency_ms"])
    for entry in event["trace"]:
        outcome = entry["result"].get("status", "ok")
        observe(entry["tool"], outcome, entry["latency_ms"])


def snapshot(store):
    with store.transaction() as execute:
        routes = execute("""SELECT source,requested,actual,runs,calls,unmetered,input_tokens,output_tokens
                            FROM route_totals ORDER BY source,requested,actual""").fetchall()
        counts = execute("SELECT service,status,count(*) FROM ticket_state GROUP BY service,status").fetchall()
        totals = execute("""SELECT mode,component,outcome,count(*) FROM measurements
                            GROUP BY mode,component,outcome""").fetchall()
        recent = execute("""SELECT latency_ms FROM measurements WHERE component='investigation'
                            ORDER BY observed_at DESC LIMIT 500""").fetchall()
        incidents = execute("SELECT payload FROM catalog WHERE kind='incident'").fetchall()
        articles = execute("SELECT payload FROM catalog WHERE kind='article'").fetchall()
    status = Counter(dict.fromkeys(STATUSES, 0))
    backlog = Counter(dict.fromkeys([*SERVICES, ""], 0))
    for service, state, count in counts:
        status[state] += count
        if state not in ("assigned", "linked"):
            backlog[service] += count
    values = sorted(row[0] for row in recent)
    calls = Counter()
    for mode, component, outcome, count in totals:
        if component.startswith("llm_"):
            component = component.rsplit("_", 1)[0]
        calls[mode, component, outcome] += count
    fields = ("source", "requested", "actual", "runs", "calls", "unmetered", "input_tokens", "output_tokens")
    return {"routes": [dict(zip(fields, row)) for row in routes], "statuses": dict(status), "backlog": dict(backlog),
            "measurements": [{"mode": mode, "component": component, "outcome": outcome, "count": n}
                             for (mode, component, outcome), n in calls.items()],
            "samples": len(values), "p95_ms": round(values[math.ceil(0.95 * len(values)) - 1], 2) if values else None,
            "active_incidents": sum(json.loads(r[0])["state"] != "Resolved" for r in incidents),
            "approved_articles": sum(json.loads(r[0])["approved"] for r in articles)}


def prometheus(data):
    lines = []
    for metric, group, label in [("tickets", "statuses", "status"), ("open_tickets", "backlog", "service")]:
        lines.append(f"# TYPE relay_{metric} gauge")
        for value, n in data[group].items():
            value = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            lines.append(f'relay_{metric}{{{label}="{value}"}} {n}')
    for name in ("active_incidents", "approved_articles", "p95_ms"):
        if data[name] is not None:
            lines.extend([f"# TYPE relay_{name} gauge", f"relay_{name} {data[name]}"])
    for metric in ("runs", "calls", "unmetered", "input_tokens", "output_tokens"):
        lines.append(f"# TYPE relay_route_{metric}_total counter")
        for row in data["routes"]:
            labels = ",".join(f'{key}="{row[key]}"' for key in ("source", "requested", "actual"))
            lines.append(f'relay_route_{metric}_total{{{labels}}} {row[metric]}')
    lines.append("# TYPE relay_calls_total counter")
    for row in data["measurements"]:
        labels = ",".join(f'{key}="{row[key]}"' for key in ("component", "mode", "outcome"))
        lines.append(f'relay_calls_total{{{labels}}} {row["count"]}')
    return "\n".join(lines) + "\n"
