# What Relay evaluates

Relay investigates incidents in two example SaaS products. Workspace covers collaboration and sign-in. Analytics covers reports and exports. These are configurable service names, not historical labels or connected vendors.

## Keep the bilingual benchmark separate

Run `python dataset_download.py`, then `python audit_data.py` with the directory containing the five Kaggle v14 CSVs. The default download copies only the first file. Counts below use distinct nonempty bodies after case, punctuation and number normalization in ticket_data.group_key. Overlap is against the default file. Number normalization can merge distinct requests and exact matching misses paraphrases.

| Snapshot | Rows | Body groups | Shared | Decision |
|---|---:|---:|---:|---|
| aa_dataset-tickets-multi-lang-5-2-50-version | 28,587 | 28,558 | 28,558 | Keep as frozen English/German baseline |
| dataset-tickets-multi-lang-4-20k | 20,000 | 19,985 | 8,395 | Do not pool or use as independent holdout |
| dataset-tickets-multi-lang3-4k | 4,000 | 3,999 | 0 | Reserve for language transfer after label mapping |
| dataset-tickets-german_normalized | 2,125 | 2,125 | 0 | Optional German queue and priority stress test |
| dataset-tickets-german_normalized_50_5_2 | 13,178 | 13,176 | 0 | Same limitation, no type labels |

Zero shared groups does not establish independent provenance. German variants lack type labels. The default snapshot has 16,338 English and 12,249 German tickets. Seven body groups have conflicting queues. Technical Support has 8,362 examples versus 405 for General Inquiry. Keep grouped splits and per-class support, macro F1 and balanced accuracy. The service outage queue covers only 1,148 tickets. Do not equate historical queue accuracy with an incident diagnosis. Answers and tags stay outside classifier inputs.

The [lite relevance file](tests/cases/relevance_lite.csv) contains all 85 pilot judgments and adds 79 pairs on the same 20 queries. These are assistant judgments, not independent human labels. The scores CSV is model output. Use them for exploratory retrieval experiments only.

## Evaluate decisions against changing evidence

The snapshots do not supply a timestamped product incident register, deployment history or verified action outcomes. Use separate, versioned incident and knowledge records. Do not infer outages from a public search, similar text or report counts. If a concrete vendor dependency is introduced, prefer its official incident feed with scoped product, timestamp, expiry and provenance. Never submit the raw ticket to a public search engine.

The new report index starts at deployment. It counts other tickets created in the past 24 hours with one distinct structured code and the same product. Evidence is advisory. Historical tickets are indexed only on a subsequent clarification. No other ticket text is passed to the planner.

## Reproduce the playground

Run `python record_demo.py` for offline baselines. With a local Gemini key, `python record_demo.py --gemini` incurs model usage on synthetic inputs. Both write incremental records to runs/demo.json in an isolated SQLite experiment. Inspect the result before deliberately copying a complete four-mode run into showcase/runs.json. Never export production tickets. The public /demo/compare route shows these routing runs. The separate /demo page shows downloadable export examples. Desk APIs, metrics and live comparisons retain their existing authentication.

Two scenarios differ only in whether the same export incident is still active at intake. Two additional examples cover a login and German billing. The expected decision is a proposed target or manual review. If the incident closes after the proposal, simulate approval and verify the stale operation does not commit. The displayed call and token counts exclude retries and fixture setup. These examples test behavior, not statistical superiority. For future comparisons freeze an independently reviewed set with novel services, ambiguity, contradictory evidence and tool failures. Report repeated runs, missing evidence, unexpected writes, handoffs, latency and tokens by difficulty.
