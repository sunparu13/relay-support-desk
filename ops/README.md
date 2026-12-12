# Relay observability

The inbox and [monitor](http://127.0.0.1:8000/assets/monitor.html) read the same database. Starting with an empty database gives zero counts and no p95 until the first investigation commits. The monitor refreshes every 30 seconds. Prometheus scrapes every 15 seconds. The external query sees previously scraped, committed counts, so the current pending investigation can be missing.

## Local stack

Run `python ops/start.py` from the repository root with Docker Compose installed. Ports 3000 and 8000 must be free. [Provisioning](grafana/) creates a Prometheus source and an eight-panel dashboard. The [overlay](../compose.monitor.yaml) keeps the MCP server and Prometheus inside the Compose network. Only the desk and Grafana UI bind loopback. The starter checks for a real MCP sample. Missing data, backend warnings and connection failures do not count as successful probes.

The local starter generates a dedicated caller secret, a local Grafana administrator password and a Viewer service account token. The desk receives only the caller secret. The MCP container uses the Grafana token. The starter uses the local Grafana service account API. Keep administrator credentials out of the web app. Rotate credentials separately for shared installations and pin reviewed container digests.

## Existing Grafana instance

1. Scrape the desk's `/metrics` with job name `relay`. The hosted deployment requires the same authorization as the console. Restrict access to a trusted network.
2. Configure a Prometheus data source. Import [relay.json](grafana/relay.json) with UID `relay-prometheus` or change the datasource references in the dashboard and set `GRAFANA_DATASOURCE_UID` in Relay.
3. Run the [official Grafana MCP server](https://github.com/grafana/mcp-grafana) using Streamable HTTP, the Prometheus tool category and write operations disabled. Allowlist the listener host. Configure a Grafana service account scoped to read the required data source and an independent MCP caller token. Use HTTPS between hosts.
4. Set `GRAFANA_MCP_URL` including the MCP path and `MCP_GRAFANA_SERVER_TOKEN` on Relay. Optionally set `GRAFANA_DASHBOARD_URL`. Check the **Monitor** page or run `python mcp_client.py` in the same environment. The client initializes a session, discovers `query_prometheus` and issues one fixed instant query per lookup. Only the configured service name varies. Neither user text nor model-generated PromQL is accepted.
5. The verified signal is the number of open desk tickets by service. The independent incident register is authoritative for incident proposals. Missing telemetry is unknown. A Grafana connection failure never creates an incident.

## Metric definitions

- `relay_tickets` counts current tickets by state. `relay_open_tickets` excludes linked and assigned tickets. An empty service label indicates unspecified service.
- `relay_calls_total` counts committed investigations, tool calls and LLM classification and planning attempts by mode, component and outcome. This excludes HTTP probe requests and investigations whose transactions rolled back.
- `relay_p95_ms` is the nearest-rank p95 of the latest 500 recorded investigation durations, including failures. It excludes human wait time and database commit latency.
- `relay_active_incidents` and `relay_approved_articles` count operational records. Legacy tickets contribute to state totals, but historical durations are never fabricated.
