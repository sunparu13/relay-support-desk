# Testing and evaluating Relay

Run commands from the repository root in an activated Python 3.12 environment. Install `requirements.txt` for tests. The default commands require neither model weights nor external credentials.

## 1. Fast feedback

```bash
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p 'test_mocks.py' -v
python -m pytest -m "not full" -q
node tests/console.js
```

Pytest also discovers the standard-library tests. Do not add the two totals. The mock suite controls model output, HTTP responses, tool timeouts and returned evidence. It checks which tools were called and makes a complete offline pass through the generation harness. Node tests use the real API and a minimal DOM stand-in. Browser layout still needs separate verification.

For the PostgreSQL integration test set `TEST_POSTGRES_URL` to a disposable database. It creates tables and writes a test ticket. The normal local tests use temporary SQLite files.

## 2. Repeatable sandbox scenarios

```bash
python evaluate_resolution.py --check
python evaluate_resolution.py --group edge --check --output runs/edges.json
python evaluate_resolution.py --group all --check --output runs/resolution.json
```

The isolated evaluator inserts its own versioned records from scenario_fixtures.py. The app never imports these test records. The default group preserves the seven original cases. [resolution.json](tests/cases/resolution.json) adds nine edge cases and twelve investigation cases. Run `python evaluate_resolution.py --mode baseline --group investigation --check` to isolate these new cases. Add a row with a unique name, group, message, language, service, expected first decision, reviewer action and final target. A reply case also supplies reply_service and can supply reply_message. The optional required_tools list checks successful observations without prescribing tool order. evidence_id checks the incident or first ranked guide returned. These checks do not establish factual accuracy of the generated explanation. The --check flag requires both a correct outcome and all annotated observations. A rejection must have a null target. Use `--cases path/to/cases.json` for a separate suite. The simulation verifies the persisted action and target, not just the rationale. [An earlier 16-case rule run](reports/resolution_extended.json) shows input, observations, decisions and writes.

### Compare the routing policies

Use the same scenarios and the same model for all model-backed paths. For a configured chat endpoint replace the model path flag and value with `--chat`. External calls transmit fixture text and may incur costs.

```bash
python evaluate_resolution.py --mode baseline --group all --output runs/baseline.json
python evaluate_resolution.py --mode workflow --group all --model_path models/Qwen3-0.6B
python evaluate_resolution.py --mode agent --group all --model_path models/Qwen3-0.6B
python evaluate_resolution.py --mode auto --group all --model_path models/Qwen3-0.6B
python evaluate_resolution.py --compare --group all --model_path models/Qwen3-0.6B --output runs/comparison.json
```

For Qwen3.5-4B, install the local model dependencies and download the checkpoint once. The console and resolution evaluator can share the same directory.

```bash
python -m pip install -r requirements-llm.txt
export LOCAL_MODEL_PATH=./models/Qwen3.5-4B
hf download Qwen/Qwen3.5-4B --local-dir "$LOCAL_MODEL_PATH"
python evaluate_resolution.py --compare --group all --output runs/qwen35-4b.json
```

With a local checkpoint, the resolution evaluator uses greedy decoding and disables thinking. An explicit `--model_path` or `--chat` takes precedence over `LOCAL_MODEL_PATH`. Setting the variable alone keeps the default evaluation offline on Baseline. The historical classifier in `main.py` has its own model selection.

Choose either a single mode or `--compare`. The latter runs each case four times, rotates the starting mode and uses separate databases with identical fixtures. Live Grafana readings are excluded. The default baseline uses rules. Add `--baseline tfidf` to share a balanced classifier trained on the training split between Baseline and Auto. The web equivalent is `USE_BASELINE=1`. Each run replaces its output files. Use distinct filenames for repeated experiments. Each completed row is flushed to a sibling JSONL file before the next run.

Compare cases by name across modes. The JSON report groups summaries and case details by mode. Inspect these measures together.

- `success_rate` covers the entire simulated process, including the reviewer. `manual_assignment` counts reviewer-supplied teams. `proposal_accuracy` scores the system's proposed target on cases requiring a target, including after clarification. Missing proposals count as misses. Expected handoffs and rejections are excluded.
- Inspect errors, unexpected and duplicate writes, handoff and clarification precision and recall. A reply can add another investigation, so route counts can exceed the number of tickets.
- Compare median and p95 investigation time, tool calls, model calls and tickets without inference. Compare input_tokens and output_tokens alongside unmetered_calls. Missing usage is unknown. The report does not estimate monetary cost. A review_warning flags disagreement with the topic rule and leaves the proposed target unchanged.

These selected cases test behavior. The scripted controller in tests/test_routing.py checks orchestration only. Before choosing a policy, freeze routing rules and compare all four on held-out tickets with independently reviewed actions and targets. Report paired disagreements by difficulty and language alongside overall results.

## 3. Full model generation

[triage.json](tests/cases/triage.json) retains the original 20 diagnostic ticket IDs. Five each are routine, very short, long or complex, and scope boundaries. The references come from the original CSV. Cross-domain decisions and saved legacy predictions are excluded. Add examples with a unique integer ticket_id, group, text, language and reference labels. Treat these examples as development data. They are small, selected and sometimes noisy.

Use either local Qwen weights or a chat-completions server that accepts JSON-object responses.

```bash
python -m pip install -r requirements-llm.txt
python evaluate_generation.py --model_path ./models/Qwen3-1.7B --thinking --output runs/qwen.json
# Equivalent real-model test through pytest
RUN_FULL=1 LOCAL_MODEL_PATH=./models/Qwen3-1.7B THINKING=1 python -m pytest -m full -s
```

For an existing local chat server, use its actual model name. A remote endpoint receives fixture text. Only configure an endpoint authorized for that data. Use the environment for any required CHAT_API_KEY.

```bash
export CHAT_BASE_URL=http://127.0.0.1:11434/v1
export CHAT_MODEL=gemma4:latest
python evaluate_generation.py --chat --output runs/chat.json
```

Each run issues multiple generations. The JSON report holds cases, model decisions, reasons, actions and a summary. The JSONL companion is synced after every completed case. Use different output paths to retain multiple runs. A new generation run replaces its output files. Batch experiments in main.py support checkpoint resume. For invalid or missing model output, the report includes an error type where available. Parsed decisions are retained without credentials or raw model reasoning.

The full check fails on structurally invalid predictions or failed business scenarios. Historical disagreement is reported independently. A reviewer must still check semantic quality and unsupported claims. For handoffs the simulated human picks the queue. A successful handoff does not validate the model's queue prediction.

## 4. Retrieval diagnostics

Install `requirements.txt` first. The lexical run needs no model. The tiny experiment adds only PyTorch and uses the same fixed training and development split. No generation request is made.

```bash
python dataset_download.py
python evaluate_retrieval.py --judgments tests/cases/relevance_pilot.csv
python -m pip install torch
python tiny_retrieval.py
python evaluate_retrieval.py --methods tfidf bm25 dense hybrid --compare_reranker --reranker models/tiny --min_score 0.9 --judgments tests/cases/relevance_lite.csv --output runs/lite
```

The tiny model learns from 19,494 nonempty tokenized title/body pairs in 22,631 training tickets. A 64-dimensional IDF-weighted mean encoder learns to distinguish matching titles and bodies from other examples in a batch. A one-layer, two-head transformer then jointly encodes up to 12 query and 32 passage tokens using the frozen embedding table, segment and overlap features. It trains on 6,144 pairs plus random and hard negatives. This is weak supervision. Other tickets can describe the same issue, and title/body matching differs from ticket-to-ticket relevance. The two components share 711,521 parameters in total. The weights and index cache remain local.

TF-IDF and BM25 search full training ticket text. Dense search uses the first 64 in-vocabulary tokens for the tiny model and exact cosine similarity. The index cache depends on text, order and model files. Hybrid search takes ten candidates per source by default, combines reciprocal ranks using `1 / (60 + rank)` and keeps ten unique tickets before optional reranking. Use `--rrf_k`, `--candidates` and `--k` to change those values. TF-IDF similarity here is separate from the supervised routing classifier.

`--min_score` applies to the final score before evidence enters the prompt. With reranking it uses the cross-encoder score. Without reranking, lexical and dense scores use different scales. Raw hybrid ranks cannot be used for relevance filtering. An empty result supplies no history. The diagnostic runner records unfiltered top-k and filtered metrics on the same judged queries. In compare mode only reranked variants receive the threshold. Scores are uncalibrated. Leave filtering off unless validated on separate data.

The rankings include the top documents, IDs and available scores. The separate review.csv omits ranking method and order. Copy it to a new path before grading. Pool and deduplicate pairs by query and ticket ID across methods, including new candidates from dense search or reranking. Never treat unjudged pairs as negatives. Re-run each method with `--judgments` pointing to the same completed pool. Compare results on the same query IDs. Report counts for partial coverage.

| Grade | Meaning for historical routing evidence |
|---|---|
| 2 | Same actionable issue and direction of request. Useful as a routing example even if the resolution differs |
| 1 | Related topic but missing a key detail or materially different product or symptom |
| 0 | Irrelevant or misleading, including reversed sender intent and a new issue inferred from an acknowledgement |

The [pilot judgments](tests/cases/relevance_pilot.csv) are AI-assigned diagnostic labels from inspecting query and candidate excerpts. They are not independent human annotations. The pool covers the union of each lexical method's first three hits on 20 selected queries. Precision and reciprocal rank require grade 2. nDCG uses graded gain. Pooled recall and ideal DCG only use judged candidates. Neither measures corpus-wide completeness. A query with no grade 2 in the pool has undefined pooled recall. The output excludes queries with missing judgments and reports the number included.

| Pilot | Precision@3 | MRR@3 | No grade-2 candidate in top 3 |
|---|---:|---:|---:|
| [TF-IDF](reports/retrieval_tfidf.json) | 0.700 | 0.850 | 3/20 |
| [BM25](reports/retrieval_bm25.json) | 0.650 | 0.775 | 4/20 |

Ticket 23712 offers marketing services. Both methods return customers asking for those services. Ticket 11625 reports a SaaS integration issue. BM25 returns login issues and downtime, while TF-IDF retrieves two direct integration examples. A reranker cannot recover an example outside its candidate set. Judge candidates at a wider cutoff and include no-match queries before tuning a rejection threshold.

### Tiny model pilot

[Summary](reports/retrieval_lite.json) · [Per-hit scores and filter decisions](reports/retrieval_lite_scores.csv) · [Expanded judgments](tests/cases/relevance_lite.csv)

The expanded pool retains 85 original judgments and adds 79 AI judgments based on excerpts, covering all raw top-three hits across eight configurations. All 20 development queries are scored for each method. Pooled recall and nDCG change with the judgment pool. Compare only within the same pool. Timings are a single local CPU run excluding model and index setup.

| Method | Precision@3 | MRR@3 | Median ms |
|---|---:|---:|---:|
| TF-IDF | 0.700 | 0.850 | 5.32 |
| BM25 | 0.650 | 0.775 | 4.71 |
| Dense | 0.733 | 0.825 | 1.84 |
| Hybrid | 0.733 | 0.825 | 6.85 |
| Hybrid + tiny cross-encoder | 0.683 | 0.775 | 7.97 |

A diagnostic cutoff of 0.9 on reranked hybrid kept 31 useful hits out of 41 returned (75.6%). It discarded ten useful hits and nine others, leaving three queries empty. Precision@3 counts empty slots as misses and fell to 31/60. For ticket 23712 the cutoff suppressed all three misleading matches. For ticket 20752 it kept three incorrect matches above 0.92 despite the German message only acknowledging campaign support. The cutoff was inspected on this pilot. It is not a deployment recommendation.

### Optional pretrained models on CPU

```bash
python -m pip install -r requirements-lite.txt
python lite_models.py bekko32
python evaluate_retrieval.py --methods dense hybrid --embedding_model models/bekko32 --judgments tests/cases/relevance_lite.csv --output runs/bekko
# Optional contextual encoder and cross-encoder
python lite_models.py granite horizon
python evaluate_retrieval.py --methods dense hybrid --embedding_model models/granite --compare_reranker --reranker models/horizon --judgments tests/cases/relevance_lite.csv --output runs/onnx
```

The presets download a tokenizer and one quantized graph per model. [Bekko](https://huggingface.co/hotchpotch/bekko-static-embedding-v1) uses 32-dimensional static embeddings without special tokens. [Granite](https://huggingface.co/onnx-community/granite-embedding-97m-multilingual-r2-ONNX) uses CLS pooling. [Horizon](https://huggingface.co/Horizon-Labs/multilingual-reranker-small) scores pairs with a sigmoid on the output logit. The adapters truncate to 256 tokens per input or pair. No pretrained results are included in the tiny pilot. New hits need fresh judgments. Run the [manual workflow](.github/workflows/retrieval.yml) to download and evaluate on a GitHub runner. It defaults to Bekko without reranking.

For a quick pipeline check append `--history_size 500` to use the first 500 shuffled training tickets. A reduced index changes the search problem. With tiny weights, train and evaluate using the same history size, seed and dataset. Use a separate model directory. Local Sentence Transformers directories are also supported with `requirements-llm.txt`.

### Generation comparison

Only the 20 historical classification cases receive retrieved examples. Sandbox cases use current service state. Adding retrieval to a remote run sends historical examples to the endpoint.

```bash
python evaluate_generation.py --model_path models/Qwen3-0.6B --output runs/no-history.json
python evaluate_generation.py --model_path models/Qwen3-0.6B --retrieval dense --output runs/dense.json
python evaluate_generation.py --model_path models/Qwen3-0.6B --retrieval hybrid --reranker models/tiny --min_score 0.9 --output runs/hybrid-filtered.json
```

Do not promote a retrieval mode from this pilot. Repeat with independent human judgments, broader English and German inputs and matched model settings. Check for near duplicates. Measure changes in queue macro-F1, high-priority recall, incorrect handoffs, latency and cost.

## GitHub Actions

[Support desk CI](.github/workflows/test.yml) runs on pushes, pull requests and manual dispatch. The first job imports the hosted app using only its runtime dependencies. The second runs the larger Python suite with a disposable PostgreSQL service, Node handler checks, local scenarios and an MCP protocol test with an HTTP test double. Reports are retained for seven days.

The monitoring job runs `ops/start.py` and `ops/verify.py` against a fresh Compose stack. It checks a real 0 → 1 → 0 backlog change by creating one ticket, waiting for the Grafana MCP reading, approving the assignment and waiting for the updated count. Only run this check in an isolated CI database. It leaves one assigned ticket behind.

[Real model evaluation](.github/workflows/generation.yml) is manually dispatched on main. Choose `generation` for the existing full test or `compare` for a four-mode report on the 28 resolution scenarios. The comparison records differences without requiring a winner or perfect scores. Check the error counts before interpreting results. In GitHub's model-evaluation environment, set variables CHAT_BASE_URL and CHAT_MODEL and secret CHAT_API_KEY if needed. Only opt in if permitted to send the test examples to that endpoint and accept any usage costs. No external model call is made by the regular CI jobs.
