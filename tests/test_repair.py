import base64
import io
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from openpyxl import load_workbook
from starlette.testclient import TestClient

from app import create_app
from export_repair import build, number, read_csv, resolve
from record_repair import SOURCE, CASES


def workbook(result):
    return load_workbook(io.BytesIO(base64.b64decode(result["xlsx"])))


def test_published_workbooks():
    demo = json.loads(Path("showcase/repair.json").read_text())
    assert demo["source"] == SOURCE and demo["cases"].keys() == CASES.keys()
    for name, result in demo["cases"].items():
        assert result["request"] == CASES[name]
        book = workbook(result)
        assert book.active["A2"].value == "00071"
        assert book.active.max_row == 5
        if name == "audit":
            assert book.active["D2"].value == "1.240,50"
            assert len(book.sheetnames) == 1
        else:
            assert book.active["D2"].value == 1240.5
            totals = dict(list(book["Summary"].values)[1:])
            if name == "finance":
                assert totals == {"München": 1120.50, "Berlin": 850}
                assert any(h["result"].get("url", "").startswith("https://learn.microsoft.com/")
                           for h in result["history"])
            else:
                assert totals == {"Online": 1287.25, "Retail": 683.25}


def test_correction_and_no_row_text_to_model():
    model = Mock()
    model.repair_action.side_effect = [
        {"tool": "inspect", "separator": "comma"},
        {"tool": "inspect", "separator": "semicolon"},
        {"tool": "build", "numbers": ["Order"]},
        {"tool": "build", "numbers": ["Net EUR"], "group": "Region", "measure": "Net EUR"}]
    result = resolve(SOURCE, "Group by region", model)
    assert result["totals"]["München"] == "1120.50"
    assert result["history"][0]["result"]["error"]
    assert result["history"][2]["result"]["error"]
    for call in model.repair_action.call_args_list:
        assert "00071" not in str(call) and "München" not in str(call)


def test_preserve_text_and_reject_bad_inputs():
    rows = read_csv('ID;Description\n0004;"=SUM(1;2)"\n0005;#N/A', "semicolon")
    sheet = workbook(build(rows, {})).active
    assert sheet["B2"].data_type == sheet["B3"].data_type == "s"
    for text in ["A;A\n1;2", "A;B\n1", "A;B\n1;2;3"]:
        with pytest.raises(ValueError):
            read_csv(text, "semicolon")
    for value in ["00071", "1.2.34", "0.123", "123456789012345", "NaN"]:
        with pytest.raises(ValueError):
            number(value, "en")


def test_repeated_calls_and_clarification():
    model = Mock()
    model.repair_action.return_value = {"tool": "inspect", "separator": "pipe"}
    assert "question" in resolve(SOURCE, "fix", model)
    assert model.repair_action.call_count == 2
    model.repair_action.return_value = {"tool": "clarify", "question": "Which column?"}
    assert resolve(SOURCE, "help", model)["question"] == "Which column?"


def test_private_repair_and_public_files(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("DESK_PASSWORD", "test-pass")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with TestClient(create_app(hosted=True)) as client:
        for path in ["/demo", "/demo/repair.json", "/demo/repair.css", "/demo/repair.js", "/demo/compare"]:
            assert client.get(path).status_code == 200
        assert client.get("/repair").status_code == 401
        assert client.post("/api/repair").status_code == 401
        client.auth = ("reviewer", "test-pass")
        assert client.get("/repair").status_code == 200
        assert client.post("/api/repair", json={}).status_code == 422
        assert client.post("/api/repair", json={"csv":"a"*400001}).status_code == 413
        with patch("chat_model.ChatModel.repair_action", side_effect=[
                {"tool":"inspect","separator":"semicolon"}, {"tool":"build","numbers":[]}]):
            r = client.post("/api/repair", json={"request":"Text", "csv":SOURCE})
        assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
        assert workbook(r.json()).active["A2"].value == "00071"
        assert "test-key" not in r.text and "test-pass" not in r.text
