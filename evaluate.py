"""Evaluate saved predictions against the original queue, priority and type."""
import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support

from ticket_data import DEFAULT_CSV, LABELS, TicketDataset, split_tickets


def classification_metrics(truth, predicted, labels):
    # Keep errors and missing predictions in the denominator.
    unknown = "unclassified"
    predicted = [value if value in labels else unknown for value in predicted]
    precision, recall, f1, support = precision_recall_fscore_support(
        truth, predicted, labels=labels, zero_division=0
    )
    counts = Counter(predicted)
    per_class = {}
    for i, label in enumerate(labels):
        per_class[label] = {
            "support": int(support[i]), "predicted": counts[label],
            "precision": float(precision[i]) if counts[label] else None,
            "recall": float(recall[i]) if support[i] else None,
            "f1": float(f1[i]) if support[i] or counts[label] else None,
        }
    matrix = confusion_matrix(truth, predicted, labels=labels + [unknown])
    return {
        "accuracy": float(matrix.trace() / len(truth)),
        "macro_f1": float(f1[support > 0].mean()),
        "balanced_accuracy": float(recall[support > 0].mean()),
        "weighted_f1": float(np.average(f1, weights=support)),
        "per_class": per_class, "rows": labels, "columns": labels + [unknown],
        "confusion_matrix": matrix[:-1].tolist(),
    }


def evaluate_slice(tickets, results):
    metrics = {"count": len(tickets)}
    for key, labels in LABELS.items():
        truth = [ticket[key] for ticket in tickets]
        predicted = [results[t["ticket_id"]].get(key) for t in tickets]
        metrics[key] = classification_metrics(truth, predicted, labels)
    metrics["high_recall"] = metrics["priority"]["per_class"]["high"]["recall"]
    return metrics


def evaluate(tickets, rows):
    results = {r["ticket_id"]: r for r in rows}
    if not tickets or len(results) != len(rows) or set(results) != {t["ticket_id"] for t in tickets}:
        raise ValueError("Missing or duplicate predictions, or wrong evaluation split")
    metrics = evaluate_slice(tickets, results)
    metrics["by_language"] = {}
    for language in sorted({t["language"] for t in tickets}):
        subset = [t for t in tickets if t["language"] == language]
        metrics["by_language"][language] = evaluate_slice(subset, results)
    metrics["status_counts"] = dict(Counter(r["status"] for r in rows))
    times = [r["latency_ms"] for r in rows]
    metrics["latency_ms"] = {"p50": float(np.percentile(times, 50)), "p95": float(np.percentile(times, 95))}
    return metrics


def evaluate_file(csv_path, path):
    config = json.loads(path.with_suffix(".config.json").read_text())
    dataset = TicketDataset(csv_path)
    if dataset.fingerprint() != config["dataset_sha256"]:
        raise ValueError("The dataset has changed")
    splits = split_tickets(dataset.load_ticket(include_history=True), config["seed"])
    tickets = splits[config["split"]][:config["limit"]]
    with path.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    report = {"config": config, "metrics": evaluate(tickets, rows)}
    output = path.with_suffix(".metrics.json")
    output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print("Saved", output)
    return report["metrics"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input_csv", default=DEFAULT_CSV)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args()
    evaluate_file(args.input_csv, args.results)
