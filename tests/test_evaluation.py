import json

import pytest

from evaluate import classification_metrics, evaluate
from main import run_batch
from ticket_data import group_key, split_tickets


def tickets():
    return [{"ticket_id": i, "text": "Subject: login", "queue": "Technical Support", "priority": "high",
             "type": "Incident", "language": "de", "group": str(i)} for i in range(5)]


def test_imbalance_and_missing_results():
    labels = ["a", "b", "c"]
    m = classification_metrics(["a"] * 9 + ["b"], ["a"] * 9 + [None], labels)
    assert m["accuracy"] == .9
    assert m["macro_f1"] == .5
    assert m["per_class"]["b"]["recall"] == 0
    assert m["per_class"]["b"]["precision"] is None
    assert m["per_class"]["c"]["recall"] is None
    assert m["confusion_matrix"][1][-1] == 1
    with pytest.raises(ValueError):
        evaluate(tickets(), [])


def test_split_reproducibility_and_isolation():
    data = [{**tickets()[0], "ticket_id": i, "group": str(i//2)} for i in range(1200)]
    split = split_tickets(data)
    assert split == split_tickets(data)
    groups = {name: {x["group"] for x in rows} for name, rows in split.items()}
    for name in groups:
        for other in groups:
            if other != name:
                assert groups[name].isdisjoint(groups[other])
    assert sum(map(len, split.values())) == 1200
    assert group_key("Sign-in 123!") == group_key("Sign in 456")


def test_crash_and_resume(tmp_path):
    seen = []

    class Predictor:
        def triage(self, ticket):
            assert set(ticket) == {"ticket_id", "text", "language"}
            seen.append(ticket["ticket_id"])
            if ticket["ticket_id"] == 1:
                raise RuntimeError("bad output")
            if seen == [0, 1, 2]:
                raise KeyboardInterrupt
            return {"queue": "Technical Support", "priority": "high", "type": "Incident"}

    output = tmp_path / "results.jsonl"
    with pytest.raises(KeyboardInterrupt):
        run_batch(Predictor(), tickets(), output, {"seed": 42})
    assert len(output.read_text().splitlines()) == 2
    with output.open("ab") as f:
        f.write(b'{"ticket_id":2')
    run_batch(Predictor(), tickets(), output, {"seed": 42})
    assert seen == [0, 1, 2, 2, 3, 4]
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [x["ticket_id"] for x in rows] == list(range(5))
    assert rows[1]["status"] == "error"
    assert evaluate(tickets(), rows)["high_recall"] == .8
    with pytest.raises(ValueError):
        run_batch(Predictor(), tickets(), output, {"seed": 3})


def test_sandbox_replay():
    from evaluate_resolution import replay
    from triage_langgraph import ResolutionAgent
    report = replay(ResolutionAgent())
    summary = report["summary"]
    assert summary["success"] == summary["count"] == 7
    assert summary["unexpected_write"] == summary["duplicate_write"] == 0
