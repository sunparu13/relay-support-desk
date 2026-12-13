"""Record synthetic tickets against an isolated catalog. No access to live desk data."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scenario_fixtures import seed_investigation_catalog
from support_tools import Incident
from ticket_service import Conflict, Review, TicketInput, TicketService, TicketStore
from triage_langgraph import ResolutionAgent, TicketTriageAgent


EXPORT = "After the update, CSV export is unavailable for our entire team. Error AZ-402. The dashboard still works."
CASES = {
    "export": ("Analytics", "Export outage", EXPORT, "INC-AZ-402"),
    "resolved": ("Analytics", "Export outage", EXPORT, "manual"),
    "login": ("Workspace", "Login failed", "I cannot sign in to my workspace.", "INC-482"),
    "invoice": ("Analytics", "Doppelte Rechnung", "Die Rechnung wurde zweimal abgebucht. Bitte prüfen Sie das dringend.", "Billing and Payments"),
}
MODES = ("baseline", "workflow", "agent", "auto")


def record(folder, name, mode, model=None):
    service, subject, body, expected = CASES[name]
    store = TicketStore(Path(folder) / f"{name}-{mode}.db")
    seed_investigation_catalog(store)
    planner = ResolutionAgent(TicketTriageAgent(model), model) if model else None
    desk = TicketService(store, planner_agent=planner)
    closed = Incident(id="INC-AZ-402", service="Analytics", topic="availability",
                      summary="Export unavailable", error_code="AZ-402", state="Resolved")
    if name in ("export", "resolved"):
        for channel in ("Scheduled", "Manual"):
            desk.create(TicketInput(service=service, subject=channel, body="Export offline. AZ-402"))
        if name == "resolved":
            store.publish(closed, revision=1)
    ticket = desk.create(TicketInput(service=service, subject=subject, body=body, mode=mode,
                                     language="de" if name == "invoice" else "en"))
    event = ticket["events"][0]
    target = ticket["proposal"]["target"] if ticket["proposal"] else ticket["status"]
    review = "No proposed write"
    if ticket["proposal"] and target == expected:
        if name == "export":
            store.publish(closed, revision=1)
        try:
            result = desk.review(ticket["id"], Review(action="approve", version=1))
            review = "Verified " + result["status"] + " · " + result["operation"]["target"]
        except Conflict:
            if name != "export":
                raise
            with store.transaction() as execute:
                assert not execute("SELECT * FROM operations").fetchall()
            retry = desk.review(ticket["id"], Review(action="retry", version=1))
            review = "Blocked · incident closed before approval. No write. Recheck → " + retry["status"]
    elif ticket["proposal"]:
        review = "Withheld · unexpected target"
    return {"path": event["mode"], "route": event["route_reason"], "target": target,
            "reason": event["note"], "ms": event["latency_ms"], "calls": event["model_calls"],
            "tools": event["trace"], "review": review}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gemini", action="store_true", help="Send synthetic fixtures to Gemini. Usage may incur charges.")
    parser.add_argument("--output", type=Path, default=Path("runs/demo.json"))
    args = parser.parse_args()
    model = None
    if args.gemini:
        from chat_model import ChatModel, GEMINI_URL
        model = ChatModel()
        if model.url != GEMINI_URL + "/chat/completions":
            raise ValueError("Clear custom chat settings before recording")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    records = {}
    with TemporaryDirectory() as folder:
        for name, (service, subject, body, expected) in CASES.items():
            runs = {}
            records[name] = dict(service=service, subject=subject, body=body, expected=expected, runs=runs)
            for mode in MODES if model else ("baseline",):
                result = record(folder, name, mode, model)
                runs[mode] = result
                print(name, mode, result["target"], len(result["calls"]), flush=True)
                args.output.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
