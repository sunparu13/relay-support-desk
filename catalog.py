"""Import one validated incident or knowledge article per JSON line from stdin."""
import argparse
import json
import os
import sys

from support_tools import Article, Incident
from ticket_service import TicketStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["incident", "article"])
    args = parser.parse_args()
    model = Incident if args.kind == "incident" else Article
    store = TicketStore(os.getenv("DATABASE_URL", "runs/support.sqlite3"))
    for line in sys.stdin:
        if line.strip():
            data = json.loads(line)
            revision = data.pop("revision", 0)
            record = model.model_validate(data)
            print(record.id, "revision", store.publish(record, revision))


if __name__ == "__main__":
    main()
