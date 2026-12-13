"""Transactional ticket handling with explicit operator review."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

import monitoring
from routing import select_route
from support_tools import error_codes, SERVICES, Incident, KnowledgeIndex, current_request
from ticket_data import QUEUES
from triage_langgraph import TOPIC_QUEUES, ResolutionAgent, TicketTriageAgent


def now():
    return datetime.now(timezone.utc).isoformat()


class Conflict(Exception):
    """The displayed ticket version or proposed action is no longer current."""


Mode = Literal["baseline", "workflow", "agent", "auto"]


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    version: int = Field(ge=0)


class TicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    subject: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=6000)
    service: str = ""
    language: Literal["en", "de"] = "en"
    mode: Mode = "baseline"

    @field_validator("service")
    @classmethod
    def validate_service(cls, value):
        if value and value not in SERVICES:
            raise ValueError("Unknown service")
        return value


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=0)
    action: Literal["approve", "reject", "assign", "reply", "feedback", "retry"]
    queue: str = ""
    service: str = ""
    note: str = Field(default="", max_length=1000)
    customer_message: str = Field(default="", max_length=2000)
    outcome: Literal["confirmed", "wrong_team", "wrong_incident", "missing_evidence", "other"] | None = None


class TicketStore:
    def __init__(self, path):
        self.path = str(path)
        self.postgres = self.path.startswith(("postgresql://", "postgres://"))
        if not self.postgres:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as execute:
            execute("""CREATE TABLE IF NOT EXISTS tickets (
                id TEXT PRIMARY KEY, version INTEGER NOT NULL, payload TEXT NOT NULL)""")
            execute("""CREATE TABLE IF NOT EXISTS operations (
                ticket_id TEXT PRIMARY KEY REFERENCES tickets(id),
                action TEXT NOT NULL, target TEXT NOT NULL, note TEXT NOT NULL)""")

            execute("""CREATE TABLE IF NOT EXISTS catalog (
                kind TEXT NOT NULL, id TEXT NOT NULL, service TEXT NOT NULL, topic TEXT NOT NULL,
                revision INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind,id))""")
            execute("""CREATE TABLE IF NOT EXISTS catalog_versions (
                service TEXT NOT NULL, topic TEXT NOT NULL, revision INTEGER NOT NULL,
                PRIMARY KEY(service,topic))""")
            execute("""CREATE TABLE IF NOT EXISTS report_codes (
                ticket_id TEXT NOT NULL REFERENCES tickets(id), service TEXT NOT NULL,
                code TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(ticket_id,code))""")
            execute("CREATE INDEX IF NOT EXISTS recent_code ON report_codes(service, code, created_at)")
            for statement in monitoring.SCHEMA:
                execute(statement)
            missing = execute("""SELECT t.id,t.payload FROM tickets t
                                 LEFT JOIN ticket_state s ON s.ticket_id=t.id WHERE s.ticket_id IS NULL""").fetchall()
            for ticket_id, payload in missing:
                old = json.loads(payload)
                execute("INSERT INTO ticket_state VALUES (?,?,?) ON CONFLICT(ticket_id) DO NOTHING",
                        (ticket_id, old["service"], old["status"]))
            execute("CREATE INDEX IF NOT EXISTS catalog_scope ON catalog(kind,service,topic)")

    def publish(self, record, revision=0):
        kind = "incident" if isinstance(record, Incident) else "article"
        with self.transaction() as execute:
            if revision == 0:
                result = execute("INSERT INTO catalog VALUES (?,?,?,?,?,?) ON CONFLICT(kind,id) DO NOTHING",
                                 (kind, record.id, record.service, record.topic, 1, record.model_dump_json()))
            else:
                result = execute("""UPDATE catalog SET payload=?, revision=revision+1
                                    WHERE kind=? AND id=? AND service=? AND topic=? AND revision=?""",
                                 (record.model_dump_json(), kind, record.id, record.service, record.topic, revision))
            if result.rowcount != 1:
                raise Conflict("Catalog revision or scope changed")
            execute("""INSERT INTO catalog_versions VALUES (?,?,1)
                       ON CONFLICT(service,topic) DO UPDATE SET revision=catalog_versions.revision+1""",
                    (record.service, record.topic))
        return revision + 1

    def catalog_version(self, service, topic):
        with self.transaction() as execute:
            row = execute("SELECT revision FROM catalog_versions WHERE service=? AND topic=?",
                          (service, topic)).fetchone()
        return row[0] if row else 0

    def records(self, kind, service, topic):
        with self.transaction() as execute:
            rows = execute("""SELECT revision,payload FROM catalog
                              WHERE kind=? AND service=? AND topic=? ORDER BY id""", (kind, service, topic)).fetchall()
        return [dict(json.loads(payload), revision=revision) for revision, payload in rows]

    @contextmanager
    def transaction(self):
        if self.postgres:
            import psycopg
            db = psycopg.connect(self.path, connect_timeout=5)
        else:
            db = sqlite3.connect(self.path, timeout=5)
            db.execute("PRAGMA foreign_keys = ON")

        def execute(query, params=()):
            if self.postgres:
                query = query.replace("?", "%s")
            return db.execute(query, params)
        try:
            yield execute
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def related_reports(self, service, code, ticket_id):
        # Advisory only. Count other reports without sharing their contents with the model.
        end = time.time()
        start = datetime.fromtimestamp(end - 86400, timezone.utc).isoformat()
        stop = datetime.fromtimestamp(end, timezone.utc).isoformat()
        with self.transaction() as execute:
            count = execute("""SELECT COUNT(*) FROM report_codes
                               WHERE service=? AND code=? AND ticket_id<>?
                               AND created_at BETWEEN ? AND ?""", (service, code, ticket_id, start, stop)).fetchone()[0]
        return {"code": code, "service": service, "hours": 24, "count": count, "as_of": stop}

    def list_tickets(self):
        with self.transaction() as execute:
            rows = execute("SELECT payload FROM tickets").fetchall()
        return sorted([json.loads(r[0]) for r in rows], key=lambda t: t["created_at"], reverse=True)

    def get(self, ticket_id):
        with self.transaction() as execute:
            row = execute("SELECT payload FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise KeyError(ticket_id)
        return json.loads(row[0])

    def save(self, ticket, operation=None):
        # The version check, action, readback and history commit in one transaction.
        with self.transaction() as execute:
            payload = json.dumps(ticket, ensure_ascii=False)
            if ticket["version"] == 0:
                result = execute("INSERT INTO tickets VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                                 (ticket["id"], ticket["version"], payload))
            else:
                result = execute("UPDATE tickets SET payload=?, version=? WHERE id=? AND version=?",
                                 (payload, ticket["version"], ticket["id"], ticket["version"] - 1))
            if result.rowcount != 1:
                raise Conflict("Ticket changed. Refresh and review the current proposal.")
            if operation and ticket["events"][-1]["action"] == "approve":
                scope = ticket.get("evidence_scope")
                if not scope:
                    raise Conflict("Proposal has no evidence version. Recheck before approval.")
                # Lock the same row as publish(), even for an initially empty catalog.
                key = (ticket["service"], scope["topic"])
                execute("""INSERT INTO catalog_versions VALUES (?,?,0)
                           ON CONFLICT(service,topic) DO NOTHING""", key)
                lock = " FOR UPDATE" if self.postgres else ""
                row = execute("SELECT revision FROM catalog_versions WHERE service=? AND topic=?" + lock, key).fetchone()
                if row[0] != scope["revision"]:
                    raise Conflict("Incident or guidance changed. Recheck before approval.")
            if operation:
                expected = (operation["action"], operation["target"], operation["note"])
                execute("INSERT INTO operations VALUES (?, ?, ?, ?)", (ticket["id"], *expected))
                actual = execute("SELECT action, target, note FROM operations WHERE ticket_id=?",
                                 (ticket["id"],)).fetchone()
                if actual != expected:
                    raise RuntimeError("Write verification failed")
            if ticket["version"] == 0 or any(e["action"] == "reply" for e in ticket["events"][-2:]):
                execute("DELETE FROM report_codes WHERE ticket_id=?", (ticket["id"],))
                codes = error_codes(" ".join(current_request(ticket)))
                if ticket["service"] and len(codes) == 1:
                    execute("INSERT INTO report_codes VALUES (?,?,?,?)",
                            (ticket["id"], ticket["service"], codes[0], ticket["created_at"]))
            monitoring.record(execute, ticket)
        return ticket


class TicketService:
    def __init__(self, store, agent=None, planner_agent=None):
        self.store = store
        self.agent = agent or ResolutionAgent()
        self.planner_agent = planner_agent
        self.llm_workflow = None
        if planner_agent:
            self.llm_workflow = ResolutionAgent(planner_agent.classifier, grafana=planner_agent.grafana,
                                                knowledge_index=planner_agent.knowledge_index)
        for investigator in (self.agent, self.llm_workflow, planner_agent):
            if investigator:
                investigator.store = store

    def investigator(self, mode):
        modes = {"baseline": self.agent, "workflow": self.llm_workflow, "agent": self.planner_agent}
        if not modes.get(mode):
            raise ValueError("Selected mode requires a configured model")
        return modes[mode]

    def investigate(self, ticket):
        subject, body = current_request(ticket)
        request = {"ticket_id": ticket["id"], "text": f"Subject: {subject}\nBody: {body}",
                   "service": ticket["service"], "language": ticket["language"]}
        started = time.perf_counter()
        ticket.update(proposal=None, assessment={}, trace=[], attempted=[], evidence_scope=None, review_warning=None)
        # Legacy workflow tickets predate LLM workflow and must stay offline.
        if "requested_mode" not in ticket:
            ticket["requested_mode"] = "agent" if ticket.get("mode") == "agent" else "baseline"
        mode = ticket["requested_mode"]
        explanation = "Explicit mode selection."
        if mode == "auto":
            mode, explanation = select_route(dict(ticket, subject=subject, body=body))
        ticket.update(mode=mode, route_reason=explanation)
        request["model_calls"] = []
        try:
            result = self.investigator(mode).investigate(request)
            ticket["assessment"] = result["assessment"]
            ticket["trace"] = result["trace"]
            ticket["reason"] = result["reason"]
            ticket["attempted"] = result["observations"]["attempted"]
            step = result["step"]
            if step == "ask_customer":
                ticket["status"] = "waiting_customer"
            elif step == "handoff":
                ticket["status"] = "manual"
            elif step in ("link_incident", "assign_ticket"):
                if step == "link_incident":
                    observed = result["observations"]
                    match = observed.get("match_incident_code", observed["find_active_incidents"])
                    target = match["incident"]["id"]
                else:
                    target = result["assessment"]["queue"]
                    suggested = TOPIC_QUEUES.get(result["observations"]["topic"])
                    if suggested and target != suggested:
                        ticket["review_warning"] = f"Topic rules suggest {suggested}. Verify the proposed team."
                ticket["evidence_scope"] = result["observations"]["scope"]
                ticket["status"] = "waiting_approval"
                ticket["proposal"] = {"action": step, "target": target}
            else:
                raise ValueError("Unsupported proposal")
        except Exception as error:
            ticket["trace"] = getattr(error, "trace", [])
            ticket["status"] = "error"
            ticket["reason"] = f"Investigation failed ({type(error).__name__}). Retry or assign manually."
        ticket["model_calls"] = request["model_calls"]
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        ticket["events"].append({"at": now(), "action": "investigated", "note": ticket["reason"],
                                 "requested_mode": ticket["requested_mode"], "mode": mode, "route_reason": explanation,
                                 "model_calls": ticket["model_calls"], "status": ticket["status"], "latency_ms": elapsed,
                                 "assessment": ticket["assessment"], "evidence_scope": ticket["evidence_scope"],
                                 "review_warning": ticket["review_warning"],
                                 "proposal": ticket["proposal"], "trace": ticket["trace"]})

    def preview(self, ticket_id, preview):
        source = self.store.get(ticket_id)
        if source["version"] != preview.version:
            raise Conflict("Ticket changed. Refresh before comparing.")
        self.investigator("workflow" if preview.mode == "auto" else preview.mode)
        # Include customer updates, never internal notes or earlier decisions.
        ticket = {key: source[key] for key in ("id", "subject", "body", "language", "service")}
        ticket.update(requested_mode=preview.mode, events=[], customer_message=source.get("customer_message", ""))
        self.investigate(ticket)
        # Only aggregate counters change. No ticket, text or preview evidence is saved.
        with self.store.transaction() as execute:
            monitoring.record_route(execute, ticket["events"][0], "preview")
        return ticket["events"][0]

    def create(self, data, ticket_id=None):
        self.investigator("workflow" if data.mode == "auto" else data.mode)
        ticket = {**data.model_dump(), "id": ticket_id or uuid.uuid4().hex, "version": 0,
                  "created_at": now(), "events": [], "operation": None, "trace": [], "attempted": [],
                  "assessment": {}, "feedback": None}
        ticket["requested_mode"] = data.mode
        # Reserve the request key before external calls. A crashed worker leaves a recoverable ticket.
        ticket.update(status="investigating", proposal=None, reason="Investigation in progress.")
        self.store.save(ticket)
        self.investigate(ticket)
        ticket["version"] = 1
        return self.store.save(ticket)

    def review(self, ticket_id, review):
        ticket = self.store.get(ticket_id)
        if ticket["version"] != review.version:
            raise Conflict("This review is out of date. Refresh the ticket.")
        status = ticket["status"]
        action = review.action
        if review.customer_message and action != "reply":
            raise ValueError("Customer text is only accepted on reply.")
        if review.outcome and action != "feedback":
            raise ValueError("Outcome is only accepted on feedback.")
        if status == "investigating" and time.time() - datetime.fromisoformat(ticket["created_at"]).timestamp() < 180:
            raise Conflict("Investigation still active. Refresh or retry after three minutes.")
        allowed = {
            "investigating": ["retry", "assign"],
            "waiting_customer": ["reply", "assign"], "manual": ["assign"],
            "waiting_approval": ["approve", "reject", "assign", "retry"],
            "error": ["retry", "assign"], "assigned": ["feedback"], "linked": ["feedback"],
        }
        if action not in allowed[status]:
            raise Conflict("Action unavailable in the current state.")
        if action in ("reject", "assign", "feedback") and not review.note:
            raise ValueError("Add a note explaining your decision.")
        event = {"at": now(), "action": action, "note": review.note, "version": review.version}
        ticket["events"].append(event)
        operation = None
        if action == "reply":
            if review.service not in SERVICES:
                raise ValueError("Select the affected service.")
            event["service"] = review.service
            event["customer_message"] = review.customer_message
            ticket["customer_message"] = review.customer_message
            ticket["service"] = review.service
            self.investigate(ticket)
        elif action == "retry":
            self.investigate(ticket)
        elif action == "reject":
            ticket.update(status="manual", proposal=None, reason="Proposal rejected. Select a team for handoff.")
        elif action == "feedback":
            ticket["feedback"] = review.note
            ticket["outcome"] = event["outcome"] = review.outcome
        else:
            if action == "assign":
                if review.queue not in QUEUES:
                    raise ValueError("Select a valid queue.")
                operation = {"action": "assign_ticket", "target": review.queue}
            else:
                if review.queue or review.service:
                    raise ValueError("Approval cannot change the approved target.")
                operation = ticket["proposal"].copy()
            operation["note"] = review.note or ticket["reason"]
            ticket["status"] = "linked" if operation["action"] == "link_incident" else "assigned"
            event["target"] = operation["target"]
            ticket.update(operation=operation, proposal=None)
        ticket["version"] += 1
        return self.store.save(ticket, operation)


def train_baseline():
    from baseline import Baseline
    from ticket_data import TicketDataset, split_tickets

    train = split_tickets(TicketDataset().load_ticket(include_history=True))["train"]
    return Baseline(train, "balanced")


def load_service(hosted=False):
    database = os.environ.get("DATABASE_URL", "runs/support.sqlite3")
    if hosted:
        if not database.startswith(("postgresql://", "postgres://")):
            raise ValueError("Hosted mode requires PostgreSQL")
        if os.getenv("USE_BASELINE") == "1" or any(os.getenv(k) for k in (
                "LOCAL_MODEL_PATH", "HISTORY_RETRIEVAL", "KB_RETRIEVAL")):
            raise ValueError("Local model weights, training and indexes require the local runtime")
    if os.getenv("USE_MCP") == "1" or os.getenv("SEED_DEMO") == "1":
        raise ValueError("Remove legacy USE_MCP and SEED_DEMO settings")
    store = TicketStore(database)
    grafana = None
    if os.getenv("GRAFANA_MCP_URL"):
        from mcp_client import Grafana
        grafana = Grafana()

    classifier = train_baseline() if os.getenv("USE_BASELINE") == "1" else None
    index = None
    if os.getenv("KB_RETRIEVAL"):
        minimum = os.getenv("KB_MIN_SCORE")
        index = KnowledgeIndex(os.environ["KB_RETRIEVAL"], os.getenv("KB_EMBEDDING"),
                               os.getenv("KB_RERANKER"), float(minimum) if minimum else None)
    baseline = ResolutionAgent(classifier, grafana=grafana, knowledge_index=index)

    from chat_model import ChatModel, gemini_settings
    llm = None
    if os.getenv("CHAT_MODEL") or os.getenv("CHAT_BASE_URL"):
        llm = ChatModel()
    elif os.getenv("LOCAL_MODEL_PATH"):
        from local_model import LocalLLM
        llm = LocalLLM(os.environ["LOCAL_MODEL_PATH"])
    else:
        gemini = gemini_settings(hosted)
        if gemini[1]:
            llm = ChatModel(gemini=gemini)
    planner_agent = None
    if llm:
        retriever = None
        method = os.getenv("HISTORY_RETRIEVAL")
        if method:
            from retrieval import build_retriever
            from ticket_data import TicketDataset, split_tickets
            train = split_tickets(TicketDataset().load_ticket(include_history=True))["train"]
            minimum = os.getenv("HISTORY_MIN_SCORE")
            retriever = build_retriever(train, method, 10, os.getenv("HISTORY_RERANKER"),
                                        os.getenv("HISTORY_EMBEDDING", "models/tiny"),
                                        float(minimum) if minimum else None)
        planner_agent = ResolutionAgent(TicketTriageAgent(llm, retriever), llm, grafana, index)
    return TicketService(store, baseline, planner_agent)
