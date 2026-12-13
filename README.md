# Relay · Resolve a CSV export ticket

[Try three downloadable examples](https://sunparu13-relay-support-desk.vercel.app/demo) · [Repair a CSV with a live model](https://sunparu13-relay-support-desk.vercel.app/repair) · [Support desk](https://sunparu13-relay-support-desk.vercel.app/)

A customer opens a semicolon-delimited file in Excel and sees one column. Finance needs numeric amounts grouped by region. Audit needs every amount verbatim. Sales asks in German for totals by channel. The file is the same. The deliverable changes with the request.

1. Open a CSV or Excel ticket in the desk and follow **Resolve with a verified Excel file**, or go directly to /repair. Check the request and attach a non-sensitive UTF-8 CSV. The model sees the request, headings and aggregate format checks. File rows stay in the application and are never included in the model prompt.
2. The model chooses tools and arguments. It can inspect a different delimiter after a failed parse, ask for clarification, query the official Microsoft Learn MCP server with a fixed documentation query or build a workbook. Repeated identical actions stop the loop. The maximum is seven calls.
3. Review the numeric fields and optional grouped totals, then download the workbook. The server reopens the workbook and checks values and types against the proposed conversion. This checks serialization, not whether the model understood every instruction. No ticket is closed or email sent automatically.

The live task uses the configured Gemini or compatible tool-calling chat endpoint. Use synthetic data. One header, up to 2,000 records, 32 columns and 300 KB. Numbers must use supported US or German formats with up to two decimal places. Only a single grouped sum is supported. Dates and identifiers stay text. No filtering, currency conversion or arbitrary code execution. File contents are processed in memory and not retained by Relay. Do not include private data in headings or requests.

To reproduce the public examples run `python record_repair.py` with a local Gemini key. This sends synthetic requests and may incur costs. Review runs/repair_v2.json before copying into showcase/repair.json. The public demo serves precomputed results. It cannot spend model quota.

## Routing lab

[Compare the four strategies](https://sunparu13-relay-support-desk.vercel.app/demo/compare) · [Data and evaluation](DATA.md)

Try **Export · active**, then **Export · resolved**. The same ticket needs a different decision when a service incident closes. Compare tool observations, model usage and the simulated approval check. All four strategies reached the expected decision on all four selected examples. This small replay does not demonstrate a quality advantage for the agent.

Run the app locally and open [the playground](http://127.0.0.1:8000/demo/compare) for the recorded walkthrough. In the live desk, Auto is preselected when a model is configured. Choose Baseline to keep ticket text local. A live comparison reruns four investigations sequentially against current evidence and may incur costs.

An English/German support desk with automatic routing or per-ticket mode selection, human approval and transactional assignment. The desk starts empty. It uses its own incident and knowledge register, with optional read-only metrics from an external Grafana MCP server. The separate offline benchmark evaluates classification and retrieval.

[Tests, real generation and retrieval evaluation](TESTING.md) · [Vercel setup](VERCEL.md) · [Technical design](Technical_Document.md)

## Open the console

Use Python 3.12 from the repository root. No model or dataset download is required for the baseline.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open [the support desk](http://127.0.0.1:8000) or [operations](http://127.0.0.1:8000/assets/monitor.html). The app uses FastAPI with a Starlette fallback. By default SQLite stores the data in `runs/support.sqlite3`. Use `DATABASE_URL` for PostgreSQL, or run `docker compose up --build` for a loopback-only PostgreSQL installation. Choose a fresh database for live intake. Previously seeded tickets are never silently deleted or counted as new investigations.

### Gemini setup

Copy `.env.example` to `.env` if the file is absent. Fill in `GEMINI_API_KEY` locally and restart the server. The backend uses the [Gemini OpenAI-compatible endpoint](https://ai.google.dev/gemini-api/docs/openai) with `gemini-3.1-flash-lite` by default. Override with `GEMINI_MODEL`. The console prioritizes explicit CHAT settings, then LOCAL_MODEL_PATH, then Gemini. An empty Gemini key disables this integration. Keep the key out of client code, logs and commits.

Use `python evaluate_resolution.py --compare --chat --group all --output runs/gemini.json` for the four-mode evaluation with a configured endpoint. Calls send scenario text and evidence to the provider and may incur costs.

### Routing modes

Choose a mode in **New ticket**. Open **Compare modes on this ticket** to run another investigation without changing the saved ticket, review state or operations. Each click uses current evidence and can incur model costs. Preview results are temporary. For a controlled comparison, run `python evaluate_resolution.py --compare --group all --chat` with a configured endpoint. See [evaluation instructions](TESTING.md#compare-the-routing-policies) for local and individual runs.

- **Baseline** uses rules or the optional `USE_BASELINE=1` TF-IDF classifier. Read tools follow a deterministic sequence. No LLM is called. This is the default in New ticket and the API, even with a model configured.
- **Workflow** calls the same LLM classifier as Agent once per investigation. Tool order and stopping decisions follow fixed rules. A new customer reply or retry starts another investigation.
- **Agent** becomes selectable in **New ticket** when `CHAT_BASE_URL` and `CHAT_MODEL` identify a chat-completions server supporting JSON responses and required function calls. Set `CHAT_API_KEY` if needed. The model sees ticket text and evidence. Use an authorized endpoint. Alternatively install the optional model requirements and set `LOCAL_MODEL_PATH` for local Qwen with constrained JSON step selection.
- **Auto** combines the three paths. A local English/German rule set chooses the investigation mode before inference. A service reply or retry reruns this policy. The inbox displays the reason, selected path and number of model calls.
- Explicit overrides persist through clarification and retry. A missing model cannot silently convert an agent ticket into a workflow ticket. If model inference fails the reviewer can retry or assign manually. The model never writes to the database directly.
- A reviewer performs each assignment or incident link in the desk database. **Recheck** refreshes stale proposals. The console keeps customer updates separate from internal notes. High-priority open tickets appear first. A disagreement between the classifier and the topic rule prompts review without changing the prediction. Email delivery and third-party ticket writes are outside this application.

API clients can send `mode` as `auto`, `baseline`, `workflow` or `agent`. **Migration** — change explicit `workflow` requests to `baseline` to retain the previous zero-LLM behavior. Existing saved offline requests remain offline. The other three choices require a configured model and can transmit ticket content to it. `requested_mode` records the selection. `mode` on a completed investigation records the actual route. Older monitoring rows labeled workflow predate this change.

### Incident register and knowledge articles

Use `DESK_SERVICES` to configure the comma-separated service list, defaulting to Workspace and Analytics. Use the same setting and database for the desk and catalog commands. Import real records from JSON Lines with one object per line. Each row commits independently.

```bash
python catalog.py incident < incidents.jsonl
python catalog.py article < articles.jsonl
# For Compose, run the importer alongside the desk
docker compose exec -T desk python catalog.py article < articles.jsonl
```

| Field | Accepted values |
|---|---|
| id, service, topic | Stable ID, enabled service, and one of login, billing, availability, product or other |
| Incident fields | summary, state (Investigating, Identified, Monitoring or Resolved), optional error_code |
| Article fields | title, steps (list of strings), approved (defaults to false) |
| revision | Omit for new records. Send the previous revision with the full updated record to resolve, correct or withdraw it |

No records are seeded. A missing incident is a negative lookup in the register, never a service health guarantee. For login and availability, the desk checks symptom wording before proposing a link. If any candidate has an error code, all candidates must have codes and exactly one must match a complete token in the report. Ambiguous matches go to manual review. Catalog changes in the same service and topic invalidate pending approvals. Click **Recheck** on existing proposals after upgrading. Articles must match the service and topic and be published. The default lightweight BM25 search reads current records. With local model dependencies installed you can enable the shared retriever in the running app.

```bash
# After training the tiny model below
KB_RETRIEVAL=hybrid KB_EMBEDDING=models/tiny KB_RERANKER=models/tiny python -m uvicorn app:app
```

`KB_MIN_SCORE` optionally rejects low scores. Validate on your own articles before enabling it. An optional, separate classification index uses `HISTORY_RETRIEVAL`, `HISTORY_EMBEDDING`, `HISTORY_RERANKER` and `HISTORY_MIN_SCORE` in both LLM modes. It requires the training dataset. Historical examples may be sent to the configured model.

### Monitoring and Grafana MCP

Operations shows requested and actual modes separately for saved investigations and previews. Previews only update anonymous counters. Unmetered calls have no reported token usage. The totals cover newly recorded runs and exclude historical calls before this upgrade.

The built-in [monitor](http://127.0.0.1:8000/assets/monitor.html) works without Docker. The [Grafana dashboard](ops/grafana/relay.json) and external MCP server use a separate Compose overlay. Run the following instead of the standalone server on port 8000.

```bash
python ops/start.py
```

The starter creates local credentials in the ignored `.env.monitor`, provisions a dedicated Grafana Viewer service account, starts PostgreSQL, Relay, Prometheus, Grafana and the official Grafana MCP container, then checks the dashboard and one real query. Sign in to [Grafana](http://127.0.0.1:3000/d/relay-operations) as admin with RELAY_GRAFANA_PASSWORD from that file. Keep the file private and retain it with the local volumes. To stop the stack without deleting data run `docker compose --env-file .env.monitor -f compose.yaml -f compose.monitor.yaml down`.

For an existing deployment, see [monitoring setup](ops/README.md). Local access is for a trusted workstation. Use the hosted authentication gate or a private authenticated proxy before sharing the console.

## Explore the data

```bash
python dataset_download.py
```

This reuses the [Kaggle v14 dataset](https://www.kaggle.com/datasets/tobiasbueck/multilingual-customer-support-tickets/versions/14) or downloads it when missing. Configure Kaggle access if prompted. Open [data_overview.ipynb](data_overview.ipynb) in VS Code with the virtual environment kernel. The executed notebook includes distribution charts, missing values, normalized template overlap, language and priority breakdowns, split checks and confusion matrices.

The split has 22,631 training, 302 development and 5,654 test tickets. The original 300 reviewed tickets and 2 matching variants stay in development. Choose changes on development data. The test set has already been used for the published comparison. Reserve a fresh holdout before making new claims after iterative tuning.

## Run the benchmark

```bash
python main.py --method tfidf --split dev
python main.py --method majority --split test
python main.py --method tfidf --split test
python main.py --method balanced --split test
python evaluate.py --results runs/balanced_test.jsonl
```

Every prediction is appended, flushed and synced to JSONL. Restart the same command after an interruption. Only an incomplete trailing record is truncated. Completed errors remain in the evaluation. Use a fresh `--output runs/another.jsonl` for a new experiment or changed settings. Use one writer per output. A quick smoke run can use `--limit 20 --output runs/smoke.jsonl`. Reports go next to the predictions. [reports](reports/) contains the reference results used in the notebook.

| Method | Queue accuracy | Queue macro-F1 | Priority macro-F1 | High recall | Type macro-F1 |
|---|---:|---:|---:|---:|---:|
| Majority | 29.29% | 0.0453 | 0.1914 | 0.00% | 0.1432 |
| TF-IDF + logistic regression | 49.77% | 0.3524 | 0.5458 | 67.60% | 0.8444 |
| TF-IDF + balanced logistic regression | 49.17% | 0.4946 | 0.5836 | 63.44% | 0.8588 |

The unweighted classifier predicted General Inquiry once and got it right, with only 1/81 recall. Class weighting found 42/81, at 42/109 precision. The weighted classifier's German and English queue macro-F1 were 0.4060 and 0.5595. Review the underlying labels before deploying any routing policy. The weighted model loses some high-priority recall and is not an across-the-board winner.

### Optional historical retrieval

Run retrieval without a generator on a CPU. After installing the project requirements and downloading the dataset, train a tiny shared embedding and cross-encoder model locally.

```bash
python -m pip install torch
python tiny_retrieval.py
python evaluate_retrieval.py --methods tfidf bm25 dense hybrid --compare_reranker --reranker models/tiny --min_score 0.9 --judgments tests/cases/relevance_lite.csv --output runs/lite
```

[The pilot](reports/retrieval_lite.json) compares eight configurations. Dense and hybrid each returned 44 directly relevant examples in 60 slots on 20 development queries. Adding the tiny cross-encoder to hybrid reduced that count to 41. The threshold is illustrative. [Testing](TESTING.md#4-retrieval-diagnostics) explains the AI judgments, limitations, CPU presets and generation comparison.

For a separate optional generation run, keep model settings identical across the two commands.

```bash
python -m pip install -r requirements-llm.txt
hf download Qwen/Qwen3-0.6B --local-dir ./models/Qwen3-0.6B
python main.py --method llm --model_path models/Qwen3-0.6B --limit 20 --output runs/qwen-small.jsonl
python main.py --method llm --model_path models/Qwen3-0.6B --retrieval dense --limit 20 --output runs/qwen-small-dense.jsonl
```

Use `--retrieval hybrid --reranker models/tiny` to try fusion and reranking. All modes index training examples only. The new retrieval path fingerprints the index text and retrieval weights. Keep the generator directory immutable across restarts. The legacy `--rag` option still uses Chroma and requires local Qwen3-Embedding-0.6B weights. Neither path adds model downloads to the hosted app.

## Test the workflow

```bash
python -m pytest -q
node tests/console.js  # optional, Node 20+ and the active Python environment
python evaluate_resolution.py
python langgraph_export.py
```

The seven original scripted sandbox scenarios check the initial decision, durable target, terminal state, unexpected writes and duplicate writes. See [local workflow results](reports/resolution_rules.json). A simulated reviewer supplies a team for manual cases. These are functional checks only. Run `evaluate_resolution.py --model_path ./models/Qwen3-1.7B` to compare a model on the same fixtures.

Use `python evaluate_resolution.py --group all --check` to include nine more edge cases. See [TESTING.md](TESTING.md) for the opt-in full model suite, the separate 20-ticket generation set and the top-k review process.

See [Technical_Document.md](Technical_Document.md) for the architecture, data assumptions and remaining limitations.
