# Validation record

## Offline question quality regressions

- Deterministic replay passed for all 12 general-topic acceptance cases and all 3 reported Wusong regressions (15/15 fixture assertions). The replay command was `PYTHONPATH=. uv run python scripts/quiz_quality_eval.py baseline` from `backend/`.
- The general-topic reference run published 12 questions using the `generate` and `review` stages. It used frozen local evidence and did not call a model or search provider.
- All 3 Wusong regressions remain non-publishable. `wusong-q02-subjective-events` is low-value and ambiguous, with a false distractor; `wusong-q09-answer-omission` has an omitted correct option, a false distractor, and unsupported explanation; `wusong-q05-display-and-explanation` also fails the structural option-ID check.
- Blind review tests confirm an `unknown` option yields a search hint and blocks publication until repaired; an unsupported choice is not converted into a false answer. Exact source quotes remain mandatory for published answers and explanations.

## Retrieval policy checks

- The quiz-v2 adapter and LangGraph shared executor matched on seven deterministic cases: partial success, 429, 434 capacity fallback, credentials rejection, mixed retryable/non-retryable failures, empty evidence, and budget rejection.
- The synthetic matrix exercised the 434 fallback in 1 of 7 cases. This is a test-case ratio only; no production fallback rate can be inferred from it.
- The job ceiling remains 4 Tavily requests and 8 reserved credits. A search at advanced depth reserves 2 credits; one at basic depth reserves 1. The tests verify Extract reservation accounting separately, including providers that report zero usage.
- All calls used mocked HTTP responses. Tavily-reported live credits: **not measured**. Provider latency and production p95 latency: **not measured**. Offline test runtimes measure local validation only, not network or model latency.

## Test evidence

- `tests/test_search_strategy.py`: 27 passed; mocked adapter parity, retries, budget checks, telemetry, backward-compatible checkpoints, and date-filter-preserving 434 fallback.
- `tests/test_graph_quality.py` and `tests/test_retrieval_policy.py`: 14 passed; grounded publication, partial recovery, targeted supplements, Extract gating, and stale-source rejection.
- `tests/test_grounded_review.py` and `tests/test_quality_cases.py`: 67 passed; option-level evidence, all-true multi-select rejection, and frozen general-topic/Wusong cases.
- `tests/test_live_topics.py`, `tests/test_generation_workflow.py`, and `tests/test_worker.py`: 30 passed; quiz-v2 partial recovery, graph restoration, and legacy worker behavior.

The offline-only data confirms the quality gates and budget behavior but cannot establish real-provider fallback frequency, end-to-end latency, or live billing. The two real provider runs below provide a small live sample.

## Real provider runs

Two real, isolated local runs were then performed against the configured Qwen and Tavily credentials. Both used a temporary schema in the local `qingzhi_test` database, which was dropped after each run.

- The default quiz-v2 path **succeeded** for `地球四季的形成原因`: 12 questions, 4 Qwen calls, 2 successful Tavily requests, 4 reported credits. Search stayed within the per-job cap. Model token usage was not persisted for this legacy route, so its actual model cost is unknown.
- The quiz-v2 result also exposed a live quality failure matching the reported issue. q01 says B and D are wrong because those factors “未被提及”; q07 rejects A, C and D as “无依据”. The model reviewer accepted the quiz. This run therefore passed the software gate but did **not** pass content-level human acceptance.
- A separate LangGraph run used 6 Qwen calls and 2 Tavily requests, reported 2 credits, and ended `GENERATION_QUALITY_FAILED`. Recorded token usage estimates the model cost at ¥0.02225. No quiz was published.
- Full generated output and evidence for the successful default-path run are in `live-run-quiz-v2.json`; the graph-run summary is in `live-run.json`.
