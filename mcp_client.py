"""One read-only query against an external Grafana MCP server."""
import asyncio
import json
import math
import os
import time

import httpx

from support_tools import SERVICES


def sample(payload):
    """Only accept a recent, unambiguous Prometheus instant vector."""
    if isinstance(payload, dict) and payload.get("warnings"):
        return {"status": "warning"}
    for key in ["data", "result"]:
        if isinstance(payload, dict) and key in payload:
            payload = payload[key]
    if payload == []:
        return {"status": "no_data"}
    if not isinstance(payload, list) or len(payload) != 1:
        raise ValueError("Expected one Prometheus series")
    timestamp, value = payload[0]["value"]
    timestamp, value = float(timestamp), float(value)
    if not math.isfinite(value) or value < 0 or not value.is_integer():
        raise ValueError("Invalid ticket count")
    if not -30 <= time.time() - timestamp <= 120:
        return {"status": "stale"}
    return {"status": "ok", "open_tickets": int(value), "timestamp": timestamp}


class Grafana:
    def __init__(self):
        self.url = os.environ["GRAFANA_MCP_URL"].strip()
        url = httpx.URL(self.url)
        private = url.host in ("localhost", "127.0.0.1", "::1", "grafana-mcp")
        if not url.host or url.userinfo or url.query or not (url.scheme == "https" or private and url.scheme == "http"):
            raise ValueError("Use HTTPS for remote Grafana MCP")
        self.token = os.environ.get("MCP_GRAFANA_SERVER_TOKEN", "").strip()
        if not self.token:
            raise ValueError("Set MCP_GRAFANA_SERVER_TOKEN for the MCP gateway")
        self.uid = os.getenv("GRAFANA_DATASOURCE_UID", "relay-prometheus")

    async def query(self, service):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        if service not in SERVICES:
            raise ValueError("Unknown service")
        args = {"datasourceUid": self.uid, "queryType": "instant", "endTime": "now",
                "expr": 'max(relay_open_tickets{job="relay",service=' + json.dumps(service, ensure_ascii=False) + '})'}
        headers = {"Authorization": f"Bearer {self.token}"}
        async with asyncio.timeout(8):
            async with httpx.AsyncClient(headers=headers, timeout=7, follow_redirects=False) as client:
                async with streamable_http_client(self.url, http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        if "query_prometheus" not in {tool.name for tool in tools.tools}:
                            raise ValueError("Grafana query tool unavailable")
                        response = await session.call_tool("query_prometheus", args)
                        if response.isError:
                            raise RuntimeError("Grafana query failed")
                        payload = response.structuredContent
                        if payload is None:
                            payload = json.loads(response.content[0].text)
                        return sample(payload)

    def backlog(self, service):
        try:
            result = asyncio.run(self.query(service))
        except Exception as error:
            result = {"status": "unavailable", "error": type(error).__name__}
        return {"service": service, **result}


if __name__ == "__main__":
    result = Grafana().backlog(SERVICES[0])
    print(result)
    if result["status"] != "ok":
        raise SystemExit(1)
