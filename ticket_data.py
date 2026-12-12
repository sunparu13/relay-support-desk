import csv
import hashlib
import random
import re
from collections import defaultdict
from pathlib import Path

DEFAULT_CSV = "data/aa_dataset-tickets-multi-lang-5-2-50-version.csv"
QUEUES = [
    "Technical Support", "Product Support", "Customer Service", "IT Support",
    "Billing and Payments", "Returns and Exchanges", "Service Outages and Maintenance",
    "Sales and Pre-Sales", "Human Resources", "General Inquiry",
]
PRIORITIES = ["low", "medium", "high"]
TYPES = ["Incident", "Request", "Problem", "Change"]
LABELS = {"queue": QUEUES, "priority": PRIORITIES, "type": TYPES}


def normalize_text(value):
    return (value or "").replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n").strip()


def group_key(body):
    """Keep punctuation, case and number variants of the same body together."""
    text = re.sub(r"\d+", "0", normalize_text(body).casefold())
    return re.sub(r"\W+", " ", text).strip()


class TicketDataset:
    def __init__(self, csv_path=DEFAULT_CSV):
        self.csv_path = Path(csv_path)

    def load_ticket(self, include_history=False):
        tickets = []
        with self.csv_path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            required = {"subject", "body"}
            if include_history:
                required.update(["queue", "priority", "type", "language"])
            missing = required.difference(reader.fieldnames or [])
            if missing:
                raise ValueError(f"Missing columns: {sorted(missing)}")
            for ticket_id, row in enumerate(reader):
                subject = normalize_text(row["subject"])
                body = normalize_text(row["body"])
                text = f"Subject: {subject}\nBody: {body}" if subject or body else ""
                ticket = {"ticket_id": ticket_id, "text": text, "language": row.get("language") or ""}
                if include_history:
                    for key, labels in LABELS.items():
                        ticket[key] = row[key].strip()
                        if ticket[key] not in labels:
                            raise ValueError(f"Invalid {key} at row {ticket_id}")
                    ticket["group"] = group_key(body or subject)
                tickets.append(ticket)
        return tickets

    def fingerprint(self):
        return hashlib.sha256(self.csv_path.read_bytes()).hexdigest()


def split_tickets(tickets, seed=42):
    """Use a separate development set for the previously inspected 300 tickets."""
    old_sample = tickets.copy()
    random.Random(42).shuffle(old_sample)
    dev_groups = {ticket["group"] for ticket in old_sample[:300]}
    groups = defaultdict(list)
    for ticket in tickets:
        groups[ticket["group"]].append(ticket)

    strata = defaultdict(list)
    splits = {"train": [], "dev": [], "test": []}
    for key, group in groups.items():
        if key in dev_groups:
            splits["dev"].extend(group)
            continue
        first = group[0]
        strata[first["queue"], first["language"], first["priority"]].append(group)

    rng = random.Random(seed)
    for stratum in strata.values():
        rng.shuffle(stratum)
        test_count = round(0.2 * len(stratum))
        for i, group in enumerate(stratum):
            splits["test" if i < test_count else "train"].extend(group)
    for subset in splits.values():
        rng.shuffle(subset)
    return splits
