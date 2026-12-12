"""Start the local monitoring stack and verify a real Grafana MCP result."""
import base64
import json
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".env.monitor"
COMMAND = ["docker", "compose", "--env-file", str(CONFIG), "-f", "compose.yaml", "-f", "compose.monitor.yaml"]


def compose(*args):
    subprocess.run([*COMMAND, *args], cwd=ROOT, check=True)


def grafana(config, path, body=None):
    token = base64.b64encode(("admin:" + config["RELAY_GRAFANA_PASSWORD"]).encode()).decode()
    request = Request("http://127.0.0.1:3000/api/" + path,
                      headers={"Authorization": "Basic " + token, "Content-Type": "application/json"},
                      data=json.dumps(body).encode() if body else None)
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def wait_for(check, seconds=100):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if check():
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise
        if time.monotonic() >= deadline:
            raise TimeoutError("Service check failed")
        time.sleep(3)


def main():
    if not shutil.which("docker"):
        raise SystemExit("Docker with the Compose plugin is required to run the Grafana stack.")
    subprocess.run(["docker", "compose", "version"], check=True)
    if not CONFIG.exists():
        with os.fdopen(os.open(CONFIG, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            for key in ["RELAY_GRAFANA_PASSWORD", "MCP_GRAFANA_SERVER_TOKEN"]:
                f.write(f"{key}={secrets.token_urlsafe(32)}\n")
    config = dict(line.split("=", 1) for line in CONFIG.read_text().splitlines() if line)
    compose("up", "-d", "prometheus", "grafana")
    wait_for(lambda: grafana(config, "health").get("database") == "ok")
    if not config.get("GRAFANA_SERVICE_ACCOUNT_TOKEN"):
        account = grafana(config, "serviceaccounts", {"name": "relay-" + secrets.token_hex(4), "role": "Viewer"})
        result = grafana(config, f"serviceaccounts/{account['id']}/tokens", {"name": "relay-mcp"})
        with CONFIG.open("a") as f:
            f.write("GRAFANA_SERVICE_ACCOUNT_TOKEN=" + result["key"] + "\n")
    compose("up", "-d", "--build")
    wait_for(lambda: grafana(config, "dashboards/uid/relay-operations")["dashboard"]["uid"] == "relay-operations")
    wait_for(lambda: subprocess.run([*COMMAND, "exec", "-T", "desk", "python", "mcp_client.py"],
                                    cwd=ROOT).returncode == 0)
    print("Verified Grafana dashboard and MCP query. Open http://127.0.0.1:8000/assets/monitor.html")


if __name__ == "__main__":
    main()
