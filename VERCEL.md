# Hosted sandbox on Vercel

The project root contains [pyproject.toml](pyproject.toml) with the explicit FastAPI entry point `hosted:app` and Python 3.12 dependencies. The local training, notebooks, model files and MCP subprocesses are outside the hosted runtime. Only the explicitly listed GET paths in demo_access.REPLAY are public. /repair and POST /api/repair require authentication. Live repair needs a server-side Gemini key or a compatible chat endpoint. The live console, its assets, APIs and metrics require authentication. Do not put live data in showcase/. See [Vercel's FastAPI deployment guide](https://vercel.com/docs/frameworks/backend/fastapi).

1. Import the Git repository into Vercel with the repository root as the project root and FastAPI as the framework. Alternatively run `vercel` from the root for a preview. Leave the build and output directory overrides empty.
2. Connect a dedicated PostgreSQL database for the sandbox. Configure separate preview and production databases and credentials. Use the provider's pooled connection string with TLS. The application creates its operational tables and indexes on first use and needs permission to create them in the selected schema.
3. Set the environment variables below, then redeploy. Keep secrets in the platform's environment settings.
4. Sign in as `reviewer` with the configured password. Verify an anonymous request to /api/tickets returns 401. Missing configuration returns 503. If Vercel deployment protection is enabled, authenticate there first.
5. Create a login ticket in a fresh test database with a configured service. Approve the proposed assignment and reload. Confirm exactly one assignment and check the Monitor page. Check that the ticket persists after a new deployment.

| Environment variable | Purpose |
|---|---|
| DATABASE_URL | Required PostgreSQL URI. No persistent files are written to the function filesystem |
| DESK_PASSWORD | Required strong, unique sandbox password. Do not use a personal password |
| DESK_SERVICES | Optional comma-separated service names, matching catalog imports |
| GRAFANA_MCP_URL, MCP_GRAFANA_SERVER_TOKEN | Optional authenticated HTTPS Streamable HTTP endpoint and client token |
| GRAFANA_DATASOURCE_UID, GRAFANA_DASHBOARD_URL | Prometheus UID and optional dashboard link |
| GEMINI_API_KEY | Optional server-side Secret in the selected Vercel environment. Use a separate key for Preview or leave it disabled |
| GEMINI_MODEL | Optional model name, defaults to gemini-3.1-flash-lite |
| CHAT_BASE_URL, CHAT_MODEL | Optional HTTPS chat endpoint ending in /v1 and a model name. Omit both for the no-cost deterministic demo |
| CHAT_API_KEY | Optional server-only provider credential |

For Gemini, leave CHAT_BASE_URL, CHAT_MODEL and CHAT_API_KEY unset. Add GEMINI_API_KEY in project settings under Environment Variables, select Secret and redeploy. Hosted mode never reads the local .env file. Keep keys out of web assets and public variables.

Agent mode sends ticket text and evidence to the configured endpoint and may incur costs. Use a provider supporting chat JSON and required function calls. Workflow calls it once per investigation. Auto may select either LLM path. Use baseline for no model calls. Clients previously specifying workflow must migrate to baseline for offline routing. Remove legacy USE_MCP and SEED_DEMO. Local models, optional ML indexes and training are not supported on hosted functions. The built-in lightweight article search works with PostgreSQL. Import data from a trusted operator environment using the same database and service names. Configure a separate Prometheus scraper to authenticate to /metrics if using the external dashboard. The deployment does not run Grafana or a separate MCP server.

Basic authentication is a shared demo gate, not individual identity or reviewer authorization. Use synthetic data only. This version has no tenant isolation, public abuse controls or durable execution queue. Keep access restricted. This project does not create a deployment or connect to a real help desk automatically.
