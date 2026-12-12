import json
from unittest.mock import Mock

import pytest

from routing import select_route
from ticket_service import Review, TicketInput, TicketService, TicketStore
from triage_langgraph import ResolutionAgent, TicketTriageAgent


@pytest.fixture
def desk(tmp_path):
    model = Mock()
    model.generate_json.return_value = {"queue": "Technical Support", "priority": "medium",
                                        "type": "Incident", "reason": "Login issue"}
    agent = ResolutionAgent(TicketTriageAgent(model), model)
    return TicketService(TicketStore(tmp_path / "test.db"), planner_agent=agent)


@pytest.mark.parametrize("body,expected", [
    ("I cannot sign in", "baseline"),
    ("Bitte senden Sie mir meine Rechnung.", "baseline"),
    ("Something strange happened", "workflow"),
    ("Alle Benutzer können sich nicht anmelden", "workflow"),
    ("Login fails. I cleared my cache.", "workflow"),
    ("Login fails. I cleared my cache and reset my password.", "agent"),
    ("Die Anmeldung funktioniert wieder. Meine Rechnung ist falsch.", "baseline"),
    ("Login failed. I was also charged twice.", "agent"),
    ("Die Anmeldung schlägt fehl. Meine Rechnung ist falsch.", "agent"),
    ("Offline after the update", "agent"),
])
def test_policy(body, expected):
    mode, why = select_route({"requested_mode": "auto", "subject": "Support", "body": body, "service": "Analytics"})
    assert mode == expected and why


def test_workflow_and_baseline_counts(desk):
    model = desk.planner_agent.planner
    for mode in ("baseline", "auto"):
        result = desk.create(TicketInput(mode=mode, subject="Login", body="Failed", service="Analytics"))
        assert result["mode"] == "baseline" and not result["model_calls"]
    model.generate_json.assert_not_called()
    for mode in ("workflow", "auto"):
        result = desk.create(TicketInput(mode=mode, subject="Login", body="I cleared my cache", service="Analytics"))
        assert result["mode"] == "workflow" and [call["stage"] for call in result["model_calls"]] == ["classification"]
        assert [x["tool"] for x in result["trace"]] == ["find_active_incidents", "search_approved_kb"]
    assert model.generate_json.call_count == 2


def test_auto_rechecks_after_reply_and_preserves_history(desk):
    model = desk.planner_agent.planner
    model.generate_json.side_effect = [
        model.generate_json.return_value,
        {"step": "search_approved_kb", "reason": "Compare the guides."},
        {"step": "find_active_incidents", "reason": "Check the register."},
        {"step": "handoff", "reason": "Review both issues."},
    ]
    ticket = desk.create(TicketInput(mode="auto", subject="Login", body="Failed. Also duplicate invoice."))
    assert ticket["status"] == "waiting_customer" and ticket["mode"] == "baseline"
    result = desk.review(ticket["id"], Review(version=1, action="reply", service="Analytics"))
    assert result["requested_mode"] == "auto" and result["mode"] == "agent"
    assert result["status"] == "manual" and not result["proposal"]
    assert set(result["trace"][1]["result"]["by_topic"]) == {"billing", "login"}
    assert [call["stage"] for call in result["model_calls"]] == ["classification", "planning", "planning", "planning"]
    assert result["events"][0]["model_calls"] == []
    assert model.generate_json.call_count == 4
    context = json.loads(model.generate_json.call_args.args[0][-1]["content"])
    assert "assign_ticket" not in context["allowed_steps"]
    assert "link_incident" not in context["allowed_steps"]


def test_missing_model_and_failure_are_visible(desk):
    with pytest.raises(ValueError):
        TicketService(desk.store).create(TicketInput(mode="workflow", subject="Help", body="unclear"))
    desk.planner_agent.planner.generate_json.side_effect = TimeoutError()
    failed = desk.create(TicketInput(mode="auto", subject="Help", body="unclear"))
    assert failed["status"] == "error" and failed["mode"] == "workflow"
    assert failed["model_calls"][0]["outcome"] == "error" and failed["operation"] is None


def test_matched_replay_counts(desk):
    from evaluate_resolution import MODES, compare, load_cases, replay

    model = desk.planner_agent.planner
    classification = model.generate_json.return_value

    def choose(messages):
        context = json.loads(messages[-1]["content"])
        if "allowed_steps" not in context:
            return classification
        return {"step": context["allowed_steps"][0], "reason": "Scripted test only"}

    model.generate_json.side_effect = choose
    cases = load_cases(group="all")
    counts = {}
    for mode in ("baseline", "workflow", "agent", "auto"):
        model.generate_json.reset_mock()
        summary = replay(desk.planner_agent, cases, mode=mode)["summary"]
        assert summary["errors"] == 0
        assert summary["trajectory_failures"] == 0
        # The scripted classifier always answers Technical Support.
        if mode in ("agent", "workflow"):
            assert summary["unexpected_write"] == 4
        else:
            assert summary["success"] == len(cases)
        assert summary["llm_calls"] == model.generate_json.call_count
        counts[mode] = summary["llm_calls"]
        if mode == "auto":
            assert set(summary["routes"]) == {"baseline", "workflow", "agent"}
    assert counts["baseline"] == 0
    assert counts["workflow"] == len(cases) + sum(c.decision == "reply" for c in cases)
    logged = []
    result = compare(desk.planner_agent, cases, logged.append)
    assert len(logged) == len(cases) * len(MODES)
    assert [r["mode"] for r in logged[:4]] == list(MODES)
    assert logged[4]["mode"] == "workflow"
    for mode in MODES:
        assert [r["case"] for r in result["cases"][mode]] == [c.name for c in cases]
        assert result["summary"][mode]["llm_calls"] == counts[mode]
    summary = result["summary"]["baseline"]
    assert summary["manual_assignment"] == 12
    assert summary["proposal_cases"] == summary["correct_proposals"] == 14


def test_preview_is_read_only(desk):
    from app import create_app
    from starlette.testclient import TestClient

    ticket = desk.create(TicketInput(subject="Login", body="Failed", service="Analytics"))
    path = f"/api/tickets/{ticket['id']}/preview"
    model = desk.planner_agent.planner
    classification = model.generate_json.return_value
    model.generate_json.side_effect = [classification, classification, {"step": "handoff", "reason": "Review"}]
    before = desk.store.get(ticket["id"])
    with TestClient(create_app(desk)) as client:
        for mode in ("baseline", "workflow", "agent", "auto"):
            response = client.post(path, json={"mode": mode, "version": 1})
            assert response.status_code == 200
            assert response.json()["requested_mode"] == mode
            assert response.json()["mode"] == ("baseline" if mode == "auto" else mode)
        assert client.post(path, json={"mode": "agent", "version": 2}).status_code == 409
        assert client.post(path, json={"mode": "other", "version": 1}).status_code == 422
    assert desk.store.get(ticket["id"]) == before


def test_compare_cli_keeps_failed_predictions(tmp_path, monkeypatch):
    from evaluate_resolution import MODES, main

    model = Mock(model="test-only")
    model.generate_json.side_effect = TimeoutError()
    monkeypatch.setattr("chat_model.ChatModel", lambda: model)
    output = tmp_path / "comparison.json"
    monkeypatch.setattr("sys.argv", ["evaluate_resolution.py", "--compare", "--chat", "--output", str(output)])
    main()
    report = json.loads(output.read_text())
    rows = [json.loads(line) for line in output.with_suffix(".jsonl").read_text().splitlines()]
    assert len(rows) == 7 * len(MODES)
    assert report["summary"]["baseline"]["errors"] == 0
    for mode in ("agent", "workflow"):
        summary = report["summary"][mode]
        assert summary["errors"] == 7
        assert summary["proposal_accuracy"] == 0
        assert summary["success"] == 0
    assert report["model"] == "test-only"
    assert report["baseline"] == "rules"


def test_compare_uses_configured_local_model(tmp_path, monkeypatch):
    import sys
    from evaluate_resolution import main

    local = Mock()
    monkeypatch.setitem(sys.modules, "local_model", local)
    monkeypatch.setenv("LOCAL_MODEL_PATH", "models/Qwen3.5-4B")
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["evaluate_resolution.py", "--compare", "--output", str(output)])
    local.LocalLLM.return_value.generate_json.side_effect = TimeoutError()
    main()
    local.LocalLLM.assert_called_once_with("models/Qwen3.5-4B", sample=False)
    report = json.loads(output.read_text())
    assert report["model"] == "Qwen3.5-4B"
    assert report["decoding"] == "greedy"
