# Support desk design

## Decisions and ownership

The offline benchmark asks whether a predictor can reproduce the historical queue, priority and type. The support desk asks whether the system can find evidence and perform an approved action. Ticket 11481 illustrates the difference. Its historical queue is Customer Service. An active sign-in incident may justify linking the same request to an incident in a simulated environment.

| Component | Responsibility |
|---|---|
| ticket_data.py | Normalize text, validate labels, separate training, development and test data |
| baseline.py | Fit a majority predictor or TF-IDF logistic regression |
| main.py and evaluate.py | Persist a prediction after each ticket and score the entire selected split |
| local_model.py and prompt.py | Optional local inference and legacy Chroma lookup |
| retrieval.py and evaluate_retrieval.py | Training-only search, rank fusion, optional reranking, score filtering and evidence review |
| tiny_retrieval.py and lite_models.py | Local contrastive training and optional quantized ONNX adapters |
| triage_langgraph.py | One structured label assessment, followed in the service by bounded investigation |
| support_tools.py and catalog.py | Read-only scoped lookups and an operator-only import CLI |
| mcp_client.py and monitoring.py | External Grafana MCP and persisted operational measurements |
| ticket_service.py | Validate state transitions, guard and verify writes, preserve feedback |
| app.py and web/ | Serve the review interface and JSON endpoints |

## Investigation and review

```mermaid
flowchart TD
    A["Incoming ticket"] --> B["Assess"]
    B --> C{"Next step"}
    C -->|New evidence needed| D["Read service or article"]
    D --> C
    C -->|Missing service| E["Wait for customer"]
    E -->|Reply| B
    C -->|Outside playbook| F["Manual routing"]
    C -->|Proposal| G["Wait for approval"]
    G -->|Reject| F
    G -->|Approve| H["Check version and target"]
    F -->|Select queue| H
    H --> I["Write and verify"]
    I --> J["Record feedback"]
```

The baseline uses deterministic routing. LLM workflow shares its playbook and calls the agent's classifier once. Auto first checks local signals in routing.py. Missing service on a login or availability issue triggers clarification. Multiple topics with a known service, repeated troubleshooting or an outage after an update can trigger agent investigation. Unknown topics, urgency, other context and messages over 45 words trigger LLM workflow. Short single-topic requests otherwise use baseline. These uncalibrated heuristics can miss paraphrases or misread negation. Multiple topics restrict the system to evidence collection and manual review because the transaction permits only one final operation.

A model call counter measures attempted classification and planning invocations, including failed attempts. It excludes embedding and reranking. Chat responses supply optional usage fields. Local generation counts input and generated token IDs. Missing usage is recorded separately. No price estimate is inferred.

The optional chat planner selects one allowlisted function at a time. Local Qwen uses JSON step selection. The server derives the service, topic, query and target from state. Every lookup is available at most once in an investigation. The application stores each ticket's mode. A reviewer handles ambiguity and authorizes every proposed action. The scope classifier and extraction of attempted steps still use English and German heuristics.

Service and topic select the active incidents and approved articles. An operator publishes new revisions independently of the model. The MCP client can query only an aggregate of Relay's service backlog through the external Grafana server. Unavailable, empty or stale readings remain visible. No customer message is sent to Grafana. A failed model or local lookup is retryable. Optional Grafana outages do not block the other tools.

An atomic version-zero insert reserves the request key and persists the input before inference. If the worker exits, the ticket stays visible. A reviewer can retry or assign after three minutes. A late worker cannot overwrite the winning version. The app persists the proposal, evidence, events and final operation. While waiting, no worker needs to remain active. A service reply starts a new bounded investigation on the saved ticket. It does not replay a model's hidden reasoning. Approval loads the saved proposal and validates the version. Each investigation captures a catalog version before reading evidence. Publication increments the version for that service and topic in the same transaction as the catalog change. Approval locks and compares that version, including for previously empty scopes. A change or a legacy proposal with no version requires a recheck. Publish only through TicketStore.publish or catalog.py. Direct SQL edits bypass this protection. Rejection records a note without creating a business operation. A manual assignment explicitly names the receiving team.

The review endpoint uses optimistic concurrency. Each transaction updates the expected ticket version and inserts at most one final operation per ticket. A readback mismatch rolls back the transaction. This guarantee is limited to the desk database. Remote writes would need downstream idempotency and reconciliation. Feedback is an audit event and does not automatically relabel training examples.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | /metrics | Prometheus exposition of status, backlog, latency, catalog and calls |
| GET | /api/monitor | JSON aggregate dashboard |
| GET | /api/monitor/grafana?service=... | On-demand external reading |
| GET | /api/tickets | List tickets with evidence and supported queues |
| POST | /api/tickets | Create with subject, body, optional service, mode (baseline, workflow, agent or auto) and language. An optional UUID Idempotency-Key prevents duplicate creation |
| POST | /api/tickets/{ticket_id}/preview | Investigate with a required mode and current version. Returns evidence and a proposed decision without saving an event. A stale version returns 409. Model calls and live reads may occur |
| POST | /api/tickets/{ticket_id}/review | Submit version, action and applicable note, queue or service |

Review actions are approve, reject, assign, reply, retry and feedback. On reply, service is mandatory and customer_message is optional. Only customer text enters the new classification and routing context. When a customer explicitly resolves a login-only issue, the new message replaces the old issue for investigation. The original remains in history. Notes stay internal. Feedback accepts an optional outcome of confirmed, wrong_team, wrong_incident, missing_evidence or other. Stale versions return HTTP 409. Invalid fields return HTTP 422. Assignment, rejection and feedback require a note. The sample app simulates both customer and reviewer roles in a single console.

## Evaluation protocol

Normalize line endings and group body variants differing in case, punctuation or numeric values. Keep the original seed-42 development sample and matching groups separate. Partition the remainder within queue, language and priority strata using the first row of each group. This controls exact template reuse but cannot detect every paraphrase. Row IDs are meaningful only with the same CSV fingerprint.

Per-class precision is undefined when there are no predictions for a class. Recall is undefined when there are no reference examples. Reports use null for those cases. Macro-F1 averages over classes with reference support. The matrix includes an unclassified column. Failures count against recall and accuracy. Latency covers one prediction, excluding fitting, model loading and disk sync. Scenario latency includes investigation and the simulated review.

## Before external use

- Automate ingestion from authorized incident and knowledge sources if needed. Enforce reviewer roles, ticket ownership, approval expiry and privacy controls.
- Add a durable intake queue, retry budgets and timeouts for slow model calls. Investigations currently run synchronously after intake. The three-minute recovery window can overlap a slow model call.
- Add pagination and structured tracing with redaction, monitor changes by language and measure latency under concurrent load. Use a dedicated migration process for schema changes.
- Validate multilingual intent detection and troubleshooting extraction on adjudicated examples, including negation, ambiguous requests and conflicting signals. The small scenario suite cannot establish operational accuracy.
- Evaluate retrieval against relevance judgments, compare tool order and cost with the fixed workflow, and measure manual intervention on representative traffic before expanding automation.
