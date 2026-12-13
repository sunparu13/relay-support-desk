"""Audit local ticket snapshots without exporting any message text."""
import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from ticket_data import DEFAULT_CSV, group_key


def inspect(path):
    groups = defaultdict(set)
    languages, queues = Counter(), Counter()
    missing = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"subject", "body", "queue", "language"}.issubset(reader.fieldnames or []):
            return None
        for row in reader:
            languages[row["language"]] += 1
            queues[row["queue"]] += 1
            missing += not row["subject"].strip()
            key = group_key(row["body"])
            if key:
                groups[key].add(row["queue"])
    return groups, queues, languages, missing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path, nargs="?", default=Path(DEFAULT_CSV).parent)
    args = parser.parse_args()
    base, queues, languages, missing = inspect(Path(DEFAULT_CSV))
    print("Queue counts", queues, "Languages", languages)
    print("Blank subjects", missing, "Conflicting queue groups", sum(len(q) > 1 for q in base.values()))
    for path in sorted(args.folder.glob("*.csv")):
        result = inspect(path)
        if result:
            groups, counts, _, _ = result
            print(path.name, "rows", counts.total(), "unique bodies", len(groups),
                  "shared with default", len(groups.keys() & base.keys()))
    pairs = []
    for name in ("pilot", "lite"):
        with Path(f"tests/cases/relevance_{name}.csv").open() as stream:
            labels = {(r["query_id"], r["ticket_id"]): r["grade"] for r in csv.DictReader(stream)}
        print(name, "queries", len({q for q, _ in labels}), "pairs", len(labels))
        pairs.append(labels)
    print("Identical graded pairs", len(pairs[0].items() & pairs[1].items()))


if __name__ == "__main__":
    main()
