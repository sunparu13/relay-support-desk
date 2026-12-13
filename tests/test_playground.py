import json
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from hosted import hosted_app
from record_demo import CASES, MODES, record
from ticket_service import Review, TicketInput, TicketService, TicketStore


def test_replay_public_read_only_without_secrets():
    with patch.dict("os.environ", {}, clear=True), patch("app.load_service") as load:
        with TestClient(hosted_app()) as client:
            for path in ["/demo", "/demo/app.js", "/demo/style.css", "/demo/runs.json"]:
                response = client.get(path)
                assert response.status_code == 200
                assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
            for path in ["/", "/api/tickets", "/api/monitor", "/metrics", "/assets/app.js",
                         "/demo/%2e%2e/api/tickets", "/demo/.env", "/demo/other.json"]:
                assert client.get(path).status_code == 503
            assert client.post("/demo").status_code == 503
        load.assert_not_called()


def test_recorded_baselines_still_match(tmp_path):
    data = json.loads(Path("showcase/runs.json").read_text())
    assert set(data) == set(CASES)
    for name, case in data.items():
        assert set(case["runs"]) == set(MODES)
        assert (case["service"], case["subject"], case["body"], case["expected"]) == CASES[name]
        result = record(tmp_path, name, "baseline")
        stored = case["runs"]["baseline"]
        assert result["target"] == stored["target"] == case["expected"]
        assert result["review"] == stored["review"]
        assert [x["tool"] for x in result["tools"]] == [x["tool"] for x in stored["tools"]]
    assert data["export"]["body"] == data["resolved"]["body"]
    assert data["export"]["runs"]["baseline"]["review"].startswith("Blocked")


def test_report_scope_and_privacy(tmp_path):
    store = TicketStore(tmp_path / "scope.db")
    desk = TicketService(store)

    def report(service, codes):
        return desk.create(TicketInput(subject="Offline", service=service, body="PRIVATE " + codes))

    report("Workspace", "AZ-402")
    report("Analytics", "AZ-4020")
    report("Analytics", "AZ-401 AZ-402")
    report("Analytics", "az-402 AZ-402")
    current = report("Analytics", "AZ-402")
    evidence = next(t["result"] for t in current["trace"] if t["tool"] == "count_related_reports")
    assert evidence["count"] == 1 and "PRIVATE" not in str(evidence)
    assert current["status"] == "manual" and not current["proposal"]
    missing = report("", "AZ-402")
    desk.review(missing["id"], Review(action="reply", service="Analytics", version=1))
    assert store.related_reports("Analytics", "AZ-402", current["id"])["count"] == 2
    with store.transaction() as execute:
        execute("UPDATE report_codes SET created_at=?", ("2000-01-01",))
    assert store.related_reports("Analytics", "AZ-402", current["id"])["count"] == 0
