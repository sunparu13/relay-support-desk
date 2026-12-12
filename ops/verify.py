"""Integration check for an isolated CI stack. Uses real HTTP, PostgreSQL and Grafana."""
import json
from urllib.request import Request, urlopen

from start import wait_for


def api(path, body=None):
    request = Request("http://127.0.0.1:8000/api/" + path,
                      headers={"Content-Type": "application/json"},
                      data=json.dumps(body).encode() if body else None)
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def reading():
    result = api("monitor/grafana?service=Workspace")
    return result.get("open_tickets") if result["status"] == "ok" else None


def main():
    if api("tickets")["tickets"]:
        raise RuntimeError("Run only against a fresh test database")
    wait_for(lambda: reading() == 0)
    ticket = api("tickets", {"subject": "Login", "body": "Unable to sign in", "service": "Workspace"})
    assert ticket["status"] == "waiting_approval"
    assert any(e["transport"] == "mcp" and e["result"]["status"] == "ok" for e in ticket["trace"])
    wait_for(lambda: reading() == 1)
    result = api("tickets/" + ticket["id"] + "/review", {"version": 1, "action": "approve"})
    assert result["status"] == "assigned"
    wait_for(lambda: reading() == 0)
    print("Verified backlog 0 -> 1 -> 0 through Grafana MCP")


if __name__ == "__main__":
    main()
