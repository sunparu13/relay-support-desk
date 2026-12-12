import json
import time

import httpx
import pytest
from starlette.testclient import TestClient

from app import create_app
from mcp_client import Grafana, sample
from support_tools import Article, Incident, search_approved_kb
from ticket_service import Conflict, Review, TicketInput, TicketService, TicketStore, load_service
from triage_langgraph import ResolutionAgent


@pytest.fixture
def store(tmp_path):
    return TicketStore(tmp_path / "operations.db")


def test_empty_desk_and_metrics(store):
    client = TestClient(create_app(TicketService(store)))
    assert client.get("/api/tickets").json()["tickets"] == []
    assert client.get("/assets/monitor.html").status_code == 200
    assert client.get("/api/monitor").json()["p95_ms"] is None
    assert client.get("/api/monitor/grafana?service=Workspace").status_code == 503
    body = {"subject": "Login", "body": "Cannot log in. PRIVATE-MESSAGE", "service": "Workspace"}
    assert client.post("/api/tickets", json={**body, "mode": "agent"}).status_code == 422
    ticket = client.post("/api/tickets", json=body).json()
    assert ticket["mode"] == "baseline"
    assert ticket["trace"][0]["result"]["incident"] is None
    assert ticket["trace"][1]["result"]["hits"] == []
    metrics = client.get("/metrics").text
    assert 'relay_open_tickets{service="Workspace"} 1' in metrics
    assert "PRIVATE-MESSAGE" not in metrics and ticket["id"] not in metrics
    review = client.post("/api/tickets/" + ticket["id"] + "/review", json={"version": 1, "action": "approve"})
    assert review.json()["status"] == "assigned"
    data = client.get("/api/monitor").json()
    assert data["backlog"]["Workspace"] == 0 and data["samples"] == 1
    assert data["statuses"]["assigned"] == 1 and data["p95_ms"] >= 0


def test_publication_revision_and_scoped_ranking(store):
    record = Article(id="guide-1", service="Analytics", topic="billing", title="Duplicate invoice",
                     steps=["Compare the invoice numbers"])
    store.publish(record)
    other = record.model_copy(update={"service": "Workspace", "id": "guide-2", "approved": True})
    store.publish(other)

    def lookup(text):
        return search_approved_kb(TicketStore(store.path), "Analytics", "billing", text)

    assert not lookup("invoice")["hits"]
    store.publish(record.model_copy(update={"approved": True}), 1)
    assert lookup("duplicate invoice")["hits"][0]["revision"] == 2
    assert not lookup("timeout")["hits"]
    with pytest.raises(Conflict):
        store.publish(record, 1)
    service = TicketService(store)
    ticket = service.create(TicketInput(subject="Charge", body="duplicate invoice", service="Analytics"))
    assert ticket["proposal"]["target"] == "Billing and Payments"
    store.publish(record, 2)
    assert not lookup("invoice")["hits"]


def test_ambiguous_incident_and_stale_target(store):
    desk = TicketService(store)
    record = Incident(id="incident-1", service="Analytics", topic="availability", summary="Reports offline")
    store.publish(record)
    req = TicketInput(subject="Offline", body="Reporting unavailable", service="Analytics")
    ticket = desk.create(req)
    store.publish(record.model_copy(update={"state": "Monitoring"}), 1)
    with pytest.raises(Conflict):
        desk.review(ticket["id"], Review(version=1, action="approve"))
    assert store.get(ticket["id"])["version"] == 1
    store.publish(record.model_copy(update={"id": "incident-2"}))
    assert desk.create(req)["status"] == "manual"


def test_modes_and_chat_function_calling(monkeypatch, store):
    monkeypatch.setenv("DATABASE_URL", store.path)
    monkeypatch.setenv("CHAT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("CHAT_MODEL", "test")
    calls = []

    def post(url, json, **kwargs):
        calls.append(json)
        if "tools" in json:
            assert json["tool_choice"] == "required"
            allowed = [tool["function"]["name"] for tool in json["tools"]]
            assert "link_incident" not in allowed
            step = "find_active_incidents" if len(calls) == 2 else "handoff"
            assert step in allowed
            message = {"tool_calls": [{"function": {"name": step, "arguments": '{"reason":"Check issue"}'}}]}
        else:
            message = {"content": '{"queue":"Technical Support","priority":"medium","type":"Incident","reason":"Login"}'}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [{"message": message}]})

    monkeypatch.setattr("chat_model.httpx.post", post)
    desk = load_service()
    client = TestClient(create_app(desk))
    assert client.get("/api/tickets").json()["agent_available"]
    payload = {"subject": "Login", "body": "Cannot log in", "service": "Workspace"}
    assert client.post("/api/tickets", json=payload).json()["status"] == "waiting_approval"
    assert not calls
    agent = client.post("/api/tickets", json={**payload, "mode": "agent"}).json()
    assert agent["status"] == "manual" and agent["mode"] == "agent"
    assert len(calls) == 3 and '"incident": null' in calls[-1]["messages"][1]["content"]
    assert agent["trace"][0]["transport"] == "local"


def test_grafana_streamable_http_protocol(monkeypatch, store):
    monkeypatch.setenv("GRAFANA_MCP_URL", "http://grafana-mcp:8000/mcp")
    monkeypatch.setenv("MCP_GRAFANA_SERVER_TOKEN", "test-token")
    methods = []
    original = httpx.AsyncClient

    def transport(request):
        assert request.headers["authorization"] == "Bearer test-token"
        message = json.loads(request.content)
        method = message["method"]
        methods.append(method)
        if method == "initialize":
            result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "protocol-test", "version": "1"}}
        elif method == "notifications/initialized":
            return httpx.Response(202)
        elif method == "tools/list":
            result = {"tools": [{"name": "query_prometheus", "inputSchema": {"type": "object"}}]}
        else:
            assert method == "tools/call"
            assert message["params"]["name"] == "query_prometheus"
            args = message["params"]["arguments"]
            assert args["expr"] == 'max(relay_open_tickets{job="relay",service="Analytics"})'
            assert "private" not in request.content.decode()
            result = {"content": [{"type": "text", "text": json.dumps({"data": [
                {"metric": {}, "value": [time.time(), "4"]}]})}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    class TestClientTransport(original):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", TestClientTransport)
    desk = TicketService(store, ResolutionAgent(grafana=Grafana()))
    ticket = desk.create(TicketInput(subject="Login", body="private ticket", service="Analytics"))
    entry = ticket["trace"][1]
    assert entry["transport"] == "mcp" and entry["result"]["open_tickets"] == 4
    assert methods == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert ticket["proposal"]["action"] == "assign_ticket"


def test_grafana_failure_is_not_an_outage(monkeypatch, store):
    monkeypatch.setenv("GRAFANA_MCP_URL", "https://example.invalid/mcp")
    monkeypatch.setenv("MCP_GRAFANA_SERVER_TOKEN", "test-token")
    assert sample({"data": []})["status"] == "no_data"
    assert sample({"data": [{"value": [0, "0"]}]})["status"] == "stale"
    with pytest.raises(ValueError):
        sample({"data": [{"value": [time.time(), "NaN"]}]})

    async def timeout(service):
        raise TimeoutError("do not expose secrets")

    client = Grafana()
    monkeypatch.setattr(client, "query", timeout)
    desk = TicketService(store, ResolutionAgent(grafana=client))
    response = desk.create(TicketInput(subject="Login", body="Failed", service="Workspace"))
    assert "do not expose" not in str(response)
    assert response["trace"][1]["result"]["status"] == "unavailable"
    assert response["proposal"]["action"] == "assign_ticket"


def test_changed_guidance_requires_recheck(store):
    from support_tools import KnowledgeIndex
    guide = Article(id="login", service="Analytics", topic="login", title="Login error",
                    approved=True, steps=["Check browser support"])
    store.publish(guide)
    desk = TicketService(store, ResolutionAgent(knowledge_index=KnowledgeIndex("bm25", None)))
    ticket = desk.create(TicketInput(subject="Login error", body="Cannot sign in", service="Analytics"))
    assert ticket["trace"][-1]["result"]["hits"][0]["id"] == "login"
    store.publish(guide.model_copy(update={"approved": False}), 1)
    with pytest.raises(Conflict):
        desk.review(ticket["id"], Review(action="approve", version=1))
    updated = desk.review(ticket["id"], Review(action="retry", version=1))
    assert updated["trace"][-1]["result"]["hits"] == []
    assert updated["version"] == 2


def test_interrupted_request_is_durable_and_duplicate_cannot_rerun(store, monkeypatch):
    agent = ResolutionAgent()
    desk = TicketService(store, agent)
    data = TicketInput(subject="Login fails", body="Need help", service="Analytics")
    attempts = []

    def interrupted(request):
        attempts.append(request)
        raise SystemExit()

    monkeypatch.setattr(agent, "investigate", interrupted)
    with pytest.raises(SystemExit):
        desk.create(data, "request1")
    with pytest.raises(Conflict):
        desk.create(data, "request1")
    assert len(attempts) == 1
    reopened = TicketService(TicketStore(store.path))
    pending = reopened.store.get("request1")
    assert pending["version"] == 0 and pending["status"] == "investigating"
    retry = Review(version=0, action="retry")
    with pytest.raises(Conflict):
        reopened.review("request1", retry)
    later = time.time() + 181
    monkeypatch.setattr("ticket_service.time.time", lambda: later)
    assert reopened.review("request1", retry)["status"] == "waiting_approval"
    pending["version"] = 1
    with pytest.raises(Conflict):
        store.save(pending)
