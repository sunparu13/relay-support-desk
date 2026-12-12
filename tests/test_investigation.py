import json
from unittest.mock import Mock

import pytest

from evaluate_resolution import load_cases, replay
from scenario_fixtures import seed_investigation_catalog
from support_tools import Article, Incident
from ticket_service import Conflict, Preview, Review, TicketInput, TicketService, TicketStore
from triage_langgraph import ResolutionAgent, TicketTriageAgent


@pytest.fixture
def desk(tmp_path):
    store = TicketStore(tmp_path / "test.db")
    seed_investigation_catalog(store)
    return TicketService(store)


@pytest.mark.parametrize("service", ["Workspace", "Analytics"])
def test_new_candidate_invalidates_existing_proposal(desk, service):
    ticket = desk.create(TicketInput(subject="Login", body="Cannot sign in", service=service))
    assert ticket["status"] == "waiting_approval"
    desk.store.publish(Incident(id="NEW", service=service, topic="login", summary="Authentication fails"))
    with pytest.raises(Conflict, match="Recheck"):
        desk.review(ticket["id"], Review(action="approve", version=1))
    with desk.store.transaction() as execute:
        assert not execute("SELECT * FROM operations").fetchall()
    refreshed = desk.review(ticket["id"], Review(action="retry", version=1))
    if service == "Workspace":
        assert refreshed["status"] == "manual"
    else:
        assert refreshed["proposal"]["target"] == "NEW"


def test_unrelated_publication_and_feedback(desk):
    ticket = desk.create(TicketInput(subject="Login", body="Cannot log in", service="Workspace"))
    desk.store.publish(Article(id="A", service="Workspace", topic="billing", title="Invoice", steps=["Check"]))
    desk.review(ticket["id"], Review(action="approve", version=1))
    updated = desk.review(ticket["id"], Review(action="feedback", version=2, note="Reviewed", outcome="confirmed"))
    assert updated["outcome"] == updated["events"][-1]["outcome"] == "confirmed"
    with pytest.raises(ValueError):
        desk.review(ticket["id"], Review(action="feedback", version=3, note="Private", customer_message="Wrong field"))


def test_reviewer_note_never_reaches_classifier_or_preview(desk):
    model = Mock()
    model.generate_json.return_value = {"priority": "medium", "type": "Request",
                                        "queue": "Billing and Payments", "reason": "Refund requested"}
    service = TicketService(desk.store, planner_agent=ResolutionAgent(TicketTriageAgent(model), model))
    ticket = service.create(TicketInput(mode="workflow", subject="Login", body="Cannot sign in"))
    update = Review(action="reply", version=1, service="Analytics", note="INTERNAL",
                    customer_message="Sign-in works again, I only need a refund.")
    result = service.review(ticket["id"], update)
    assert result["proposal"]["target"] == "Billing and Payments"
    preview = service.preview(ticket["id"], Preview(mode="workflow", version=2))
    assert preview["proposal"] == result["proposal"]
    for entry in model.generate_json.call_args_list[1:]:
        text = json.loads(entry.args[0][-1]["content"])["current_ticket"]
        assert "refund" in text and "INTERNAL" not in text and "Cannot sign in" not in text
    assert result["events"][0]["assessment"]


def test_planner_cannot_skip_error_code_verification(desk):
    model = Mock()
    model.generate_json.side_effect = [
        {"queue": "Technical Support", "priority": "high", "type": "Incident", "reason": "Outage"},
        {"step": "find_active_incidents", "reason": "Check the register"},
        {"step": "link_incident", "reason": "Guess the incident"},
    ]
    service = TicketService(desk.store, planner_agent=ResolutionAgent(TicketTriageAgent(model), model))
    ticket = service.create(TicketInput(mode="agent", subject="Offline", body="AZ-401", service="Analytics"))
    allowed = json.loads(model.generate_json.call_args.args[0][-1]["content"])["allowed_steps"]
    assert "match_incident_code" in allowed and "link_incident" not in allowed
    assert ticket["status"] == "error" and not ticket["operation"]


def test_evidence_and_action_scored_separately():
    cases = load_cases(group="investigation")
    case = next(c for c in cases if c.name == "incident code")
    case.required_tools.append("search_approved_kb")
    case.evidence_id = "INC-OTHER"
    summary = replay(ResolutionAgent(), [case])["summary"]
    assert summary["success"] == 1
    assert summary["missing_tool_cases"] == summary["missing_evidence"] == summary["trajectory_failures"] == 1


def test_usage_separates_auto_from_preview(desk, monkeypatch):
    import httpx
    import monitoring
    from chat_model import ChatModel

    monkeypatch.setenv("CHAT_MODEL", "test")
    monkeypatch.setenv("CHAT_BASE_URL", "https://example.invalid/v1")
    model = ChatModel()
    service = TicketService(desk.store, planner_agent=ResolutionAgent(TicketTriageAgent(model), model))
    usage = {"prompt_tokens": 21, "completion_tokens": 7}
    content = {"priority": "medium", "type": "Request", "queue": "Customer Service", "reason": "No details"}

    def respond(url, **kwargs):
        data = {"usage": usage, "choices": [{"message": {"content": json.dumps(content)}}]}
        return httpx.Response(200, request=httpx.Request("POST", url), json=data)

    monkeypatch.setattr(httpx, "post", respond)
    ticket = service.create(TicketInput(mode="auto", subject="Support", body="Please help"))
    assert ticket["model_calls"][0]["input_tokens"] == 21
    usage.clear()
    service.preview(ticket["id"], Preview(mode="workflow", version=1))
    data = monitoring.snapshot(desk.store)
    routes = {row["source"]: row for row in data["routes"]}
    assert routes["ticket"]["requested"] == "auto" and routes["ticket"]["actual"] == "workflow"
    assert routes["ticket"]["output_tokens"] == 7
    assert routes["preview"]["unmetered"] == 1
    assert data["samples"] == 1
    assert ticket["id"] not in monitoring.prometheus(data)


def test_scoped_login_requires_code_and_symptoms(desk):
    desk.store.publish(Incident(id="AUTH-1", service="Analytics", topic="login",
                                error_code="SSO-520", summary="Authentication failed"))
    for message in ["Login fails", "Login fails with SSO-5200", "Login works now. Ticket SSO-520"]:
        ticket = desk.create(TicketInput(subject="Help", body=message, service="Analytics"))
        assert ticket["status"] == "manual"
    ticket = desk.create(TicketInput(subject="Help", body="Login fails with SSO-520", service="Analytics"))
    assert ticket["proposal"]["target"] == "AUTH-1"
    assert [entry["tool"] for entry in ticket["trace"]] == ["find_active_incidents", "match_incident_code"]


def test_queue_disagreement_is_visible_without_changing_prediction(desk):
    classifier = Mock()
    classifier.triage.return_value = {"queue": "Human Resources", "priority": "medium", "type": "Request"}
    service = TicketService(desk.store, ResolutionAgent(classifier))
    ticket = service.create(TicketInput(subject="Login", body="Login fails", service="Analytics"))
    assert "Technical Support" in ticket["review_warning"]
    assert ticket["proposal"]["target"] == "Human Resources"
    assert ticket["status"] == "waiting_approval"
    assert not ticket["operation"]


def test_legacy_proposal_requires_recheck(desk):
    ticket = desk.create(TicketInput(subject="Login", body="Login fails", service="Workspace"))
    ticket.pop("evidence_scope")
    with desk.store.transaction() as execute:
        execute("UPDATE tickets SET payload=? WHERE id=?", (json.dumps(ticket), ticket["id"]))
    with pytest.raises(Conflict, match="Recheck"):
        desk.review(ticket["id"], Review(action="approve", version=1))
    refreshed = desk.review(ticket["id"], Review(action="retry", version=1))
    updated = desk.review(ticket["id"], Review(action="approve", version=refreshed["version"]))
    assert updated["status"] == "linked"
