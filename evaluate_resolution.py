"""Replay support cases in a fresh sandbox. Retain the original seven by default."""
import argparse
import json
import math
import os
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from ticket_service import Mode, Review, TicketInput, TicketService, TicketStore, train_baseline
from scenario_fixtures import seed_investigation_catalog
from triage_langgraph import ResolutionAgent, TicketTriageAgent

MODES = get_args(Mode)
CASES = Path(__file__).parent / "tests/cases/resolution.json"


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    group: str
    body: str
    subject: str = "Support"
    language: Literal["en", "de"]
    service: Literal["", "Analytics", "Workspace"]
    expected: Literal["link_incident", "assign_ticket", "ask_customer", "handoff"]
    decision: Literal["reply", "approve", "reject", "assign"]
    reply_service: Literal["", "Analytics", "Workspace"] = ""
    target: str | None
    reply_message: str = ""
    required_tools: list[str] = Field(default_factory=list)
    evidence_id: str | None = None


def load_cases(path=CASES, group="core"):
    cases = [Scenario.model_validate(row) for row in json.loads(Path(path).read_text(encoding="utf-8"))]
    if len({c.name for c in cases}) != len(cases):
        raise ValueError("Scenario names must be unique")
    selected = [c for c in cases if group in ("all", c.group)]
    if not selected:
        raise ValueError(f"No cases in group {group}")
    return selected


def run_case(desk, case, mode):
    started = time.perf_counter()
    data = TicketInput(mode=mode, subject=case.subject, body=case.body, service=case.service, language=case.language)
    ticket = desk.create(data)
    ticket_id = ticket["id"]
    proposal = ticket["proposal"]
    actual = proposal["action"] if proposal else {
        "manual": "handoff", "waiting_customer": "ask_customer"
    }.get(ticket["status"], "error")
    initial_assessment = ticket["assessment"]
    proposed = proposal["target"] if proposal else None
    # A simulated reviewer never corrects a wrong proposal.
    if case.expected == actual:
        if case.decision == "reply":
            reply = Review(action="reply", service=case.reply_service, customer_message=case.reply_message, version=1)
            ticket = desk.review(ticket_id, reply)
            proposed = ticket["proposal"]["target"] if ticket["proposal"] else None
        if case.decision == "assign" or ticket["status"] == "waiting_approval":
            decision = "approve" if case.decision == "reply" else case.decision
            review = Review(version=ticket["version"], action=decision,
                            queue=case.target if decision == "assign" else "", note="Scenario reviewer")
            ticket = desk.review(ticket_id, review)

    with desk.store.transaction() as execute:
        writes = execute("SELECT action, target FROM operations WHERE ticket_id=?", (ticket_id,)).fetchall()
    if case.decision == "reject":
        expected_writes, status = [], "manual"
    elif case.target and case.target.startswith("INC-"):
        expected_writes, status = [("link_incident", case.target)], "linked"
    else:
        expected_writes, status = [("assign_ticket", case.target)], "assigned"
    events = [e for e in ticket["events"] if e["action"] == "investigated"]
    trace = [entry for e in events for entry in e["trace"] if entry["result"].get("status", "ok") == "ok"]
    tools = [entry["tool"] for e in events for entry in e["trace"]]
    missing = sorted(set(case.required_tools) - {entry["tool"] for entry in trace})
    evidence = []
    for entry in trace:
        result = entry["result"]
        if result.get("incident") and not result.get("requires_code"):
            evidence.append(result["incident"]["id"])
        if result.get("hits"):
            evidence.append(result["hits"][0]["id"])
    supported = case.evidence_id is None or case.evidence_id in evidence
    return {
        "missing_tools": missing, "evidence": evidence, "expected_evidence": case.evidence_id,
        "evidence_ok": supported, "trajectory_ok": not missing and supported,
        "mode": mode, "proposed_target": proposed,
        "review_warning": ticket.get("review_warning"),
        "manual_assignment": any(e["action"] == "assign" for e in ticket["events"]),
        "investigation_ms": sum(e["latency_ms"] for e in events),
        "case": case.name, "group": case.group, "input": data.model_dump(),
        "expected": case.expected, "actual": actual, "status": ticket["status"],
        "assessment": initial_assessment, "final_assessment": ticket["assessment"],
        "events": ticket["events"], "expected_target": case.target, "writes": writes,
        "success": actual == case.expected and writes == expected_writes and ticket["status"] == status,
        "unexpected_write": any(row not in expected_writes for row in writes),
        "routes": [e["mode"] for e in ticket["events"] if e["action"] == "investigated"],
        "llm_calls": sum(len(e.get("model_calls", [])) for e in ticket["events"]),
        "duplicate_write": len(writes) > 1, "tools": tools,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def replay(agent, cases=None, on_result=None, mode=None, baseline_classifier=None):
    mode = mode or ("agent" if agent.planner else "baseline")
    if mode != "baseline" and not agent.planner:
        raise ValueError("Provide a model for workflow, agent or auto evaluation")
    results = []
    with tempfile.TemporaryDirectory() as folder:
        baseline = agent
        if agent.planner or baseline_classifier is not None:
            baseline = ResolutionAgent(baseline_classifier, grafana=agent.grafana, knowledge_index=agent.knowledge_index)
        desk = TicketService(TicketStore(Path(folder) / "replay.sqlite3"), baseline, agent if agent.planner else None)
        seed_investigation_catalog(desk.store)
        for case in cases if cases is not None else load_cases():
            row = run_case(desk, case, mode)
            results.append(row)
            if on_result:
                on_result(row)
    return summarize(results, mode, agent)


def summarize(results, mode, agent):
    durations = sorted(row["investigation_ms"] for row in results)
    eligible = [r for r in results if r["expected_target"] and r["expected"] != "handoff"]
    correct = sum(r["proposed_target"] == r["expected_target"] for r in eligible)
    summary = {"count": len(results), "mode": mode,
               "routes": dict(Counter(route for row in results for route in row["routes"])),
               "llm_calls": sum(row["llm_calls"] for row in results),
               "no_llm_tickets": sum(row["llm_calls"] == 0 for row in results),
               "transport": "grafana" if agent.grafana else "local"}
    calls = [call for row in results for event in row["events"] for call in event.get("model_calls", [])]
    summary.update({
        "unmetered_calls": sum("input_tokens" not in c for c in calls),
        "input_tokens": sum(c.get("input_tokens", 0) for c in calls),
        "output_tokens": sum(c.get("output_tokens", 0) for c in calls),
        "success_rate": sum(row["success"] for row in results) / len(results),
        "correct_proposals": correct, "proposal_cases": len(eligible),
        "proposal_accuracy": correct / len(eligible) if eligible else None,
        "missing_tool_cases": sum(bool(r["missing_tools"]) for r in results),
        "evidence_cases": sum(bool(r["expected_evidence"]) for r in results),
        "missing_evidence": sum(not r["evidence_ok"] for r in results),
        "trajectory_failures": sum(not r["trajectory_ok"] for r in results),
        "review_warnings": sum(bool(r["review_warning"]) for r in results),
        "tool_calls": sum(len(r["tools"]) for r in results),
        "errors": sum(r["status"] == "error" for r in results),
        "median_ms": round(statistics.median(durations), 2),
        "p95_ms": durations[math.ceil(0.95 * len(results)) - 1],
    })
    for key in ["success", "duplicate_write", "unexpected_write", "manual_assignment"]:
        summary[key] = sum(row[key] for row in results)
    for step in ["handoff", "ask_customer"]:
        hits = sum(row["actual"] == row["expected"] == step for row in results)
        predicted = sum(row["actual"] == step for row in results)
        support = sum(row["expected"] == step for row in results)
        summary[step] = {"support": support, "predicted": predicted,
                         "precision": hits / predicted if predicted else None, "recall": hits / support if support else None}
    return {"summary": summary, "cases": results}


def compare(agent, cases, on_result=None, baseline_classifier=None):
    """Rotate execution order. Each arm gets its own database and the same catalog."""
    if not agent.planner or not cases:
        raise ValueError("Four-way comparison requires a model and scenarios")
    if agent.grafana:
        raise ValueError("Use a fixed catalog for comparison, without live readings")
    results = {mode: [] for mode in MODES}
    with tempfile.TemporaryDirectory() as folder:
        desks = {}
        for mode in MODES:
            store = TicketStore(Path(folder) / f"{mode}.sqlite3")
            seed_investigation_catalog(store)
            baseline = ResolutionAgent(baseline_classifier, knowledge_index=agent.knowledge_index)
            planner = ResolutionAgent(agent.classifier, agent.planner, knowledge_index=agent.knowledge_index)
            desks[mode] = TicketService(store, baseline, planner)
        for i, case in enumerate(cases):
            offset = i % len(MODES)
            for mode in MODES[offset:] + MODES[:offset]:
                row = run_case(desks[mode], case, mode)
                results[mode].append(row)
                if on_result:
                    on_result(row)
    summary = {mode: summarize(rows, mode, agent)["summary"] for mode, rows in results.items()}
    return {"summary": summary, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--model_path")
    model.add_argument("--chat", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--mode", choices=MODES)
    selection.add_argument("--compare", action="store_true", help="Run the same cases in all four modes")
    parser.add_argument("--baseline", choices=["rules", "tfidf"], default="rules",
                        help="Classifier for Baseline and the baseline branch of Auto")
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--group", default="core")
    parser.add_argument("--check", action="store_true", help="Fail if any scenario fails")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    mode = args.mode or ("agent" if args.model_path or args.chat else "baseline")
    if not args.chat and not args.model_path:
        args.model_path = os.getenv("LOCAL_MODEL_PATH")
    if (args.compare or mode != "baseline") and not (args.model_path or args.chat):
        parser.error("Provide --model_path or --chat for model-backed modes")
    output = args.output or Path("runs") / ("comparison.json" if args.compare else f"resolution_{mode}.json")
    if output.suffix != ".json" or output.resolve() == args.cases.resolve():
        parser.error("Use a dedicated .json output file")
    cases = load_cases(args.cases, args.group)
    uses_baseline = args.compare or mode in ("baseline", "auto")
    classifier = train_baseline() if uses_baseline and args.baseline == "tfidf" else None
    agent = ResolutionAgent()
    name = None
    if args.compare or mode != "baseline":
        if args.chat:
            from chat_model import ChatModel
            llm = ChatModel()
            name = llm.model
        else:
            from local_model import LocalLLM
            llm = LocalLLM(args.model_path, sample=False)
            name = Path(args.model_path).name
        agent = ResolutionAgent(TicketTriageAgent(llm), llm)

    output.parent.mkdir(exist_ok=True, parents=True)
    with output.with_suffix(".jsonl").open("w", encoding="utf-8") as log:
        def save(row):
            log.write(json.dumps(row, ensure_ascii=False) + "\n")
            log.flush()
            os.fsync(log.fileno())

        if args.compare:
            report = compare(agent, cases, save, classifier)
        else:
            report = replay(agent, cases, save, mode, classifier)
    report["baseline"] = args.baseline if uses_baseline else None
    report["model"] = name
    report["decoding"] = ("chat_temperature_0" if args.chat else "greedy") if name else None
    report["group"] = args.group
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    summaries = report["summary"].values() if args.compare else [report["summary"]]
    for summary in summaries:
        print(summary)
    if args.check and any(r["success"] != r["count"] or r["trajectory_failures"] for r in summaries):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
