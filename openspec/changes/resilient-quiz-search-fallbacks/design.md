# Design

## Context

See [proposal.md](proposal.md) for the problem and scope. The backend already has a provider adapter in `backend/app/worker/search.py`, a retrieval policy in `retrieval.py`, per-query batch checkpoints in the LangGraph path, and a shared persisted generation-job budget. The default quiz-v2 path still calls `passages()` for a list of queries and only persists the completed passage set afterward; an exception from one query can therefore discard the other query's success. The LangGraph path is more resilient, but has a separate implementation and uses one batch for initial search and at most one supplement.

The backend depends on LangGraph and LangChain model integrations, but not `langchain-tavily`; Tavily requests are currently made through a project-owned `httpx` adapter. The proposal keeps the graph opt-in and does not introduce another search provider.

Official API documentation currently describes Tavily `basic`, `fast`, and `ultra-fast` search as 1 credit, and `advanced` as 2 credits; `auto_parameters` can select `advanced`, so explicit parameters are needed for predictable spend. Tavily documents 434 capacity failures for requests with `max_age_hours`. Its date filters can also remove results without a detectable publish date when `filter_by_published_date` is enabled. These details inform the fallback boundary, not the quiz's evidence standard. See [Tavily Search API](https://docs.tavily.com/documentation/api-reference/endpoint/search).

## Goals / Non-Goals

**Goals:**

- Give both generation paths one retrieval policy and one normalized search-result contract.
- Make retries, query reformulation, extraction, freshness checks, and evidence sufficiency separate, observable decisions.
- Keep search spending predictable and retain successful work across worker retries and restarts.
- Use LangChain/LangGraph for bounded orchestration while retaining application control over Tavily calls and durable job budgets.

**Non-Goals:**

- Enabling LangGraph by default, changing model routing, or changing question generation/review prompts beyond the search handoff contract.
- Adding a second search provider, a provider failover chain, or an autonomous agent that can search without application-enforced limits.
- Allowing model memory or uncited search answers to substitute for checkable source passages.

## Decisions

### 1. Share a policy service, keep provider calls in the existing adapter

Add a typed search policy/orchestrator around the existing `TavilySearch.search_one()` and `extract()` operations. Both `queue.py` (quiz-v2) and `job_search.py` (LangGraph) should call the same orchestration rules and normalized result shape. Keep provider-specific HTTP, parameter validation, URL normalization, and error parsing in `search.py`.

This avoids maintaining two fallback policies. It also avoids moving Tavily calls into an LLM-controlled tool loop, where model-generated tool calls could exceed query or credit limits. A fully separate search microservice would add deployment and persistence complexity without solving the current per-query loss.

### 2. Use explicit retry classes, not LangGraph's generic retry on a paid search node

Classify errors at the Tavily adapter boundary:

- Network failures, timeouts, 408, and server errors are transient and may be retried within the job budget using bounded backoff.
- 429 pauses until the provider's `Retry-After` (or the worker's bounded retry schedule); it does not trigger rapid retries.
- Invalid request and authentication/authorization errors stop the same request without retrying.
- 434 may retry once without `max_age_hours` only where the requested freshness can still be checked from returned source dates and the application's own date-window filter. A current-state request without adequate freshness evidence fails or changes question.

LangGraph retries a node by re-running the whole node, and its docs describe at-least-once execution; that can repeat a paid search before the node has checkpointed its result. Therefore search retries remain explicit per-query application logic. LangGraph handles conditional routing to supplementation, continuation, or failure. Generic node retry policies may be used for pure/idempotent computation nodes, not as the Tavily budget mechanism. See [LangGraph fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance).

### 3. Persist each query result before starting the next one

Use a versioned `searchBatches` job-checkpoint structure in both paths. It records the bounded query list, effective search options, per-query attempts, successful result and credit count, failure class and retry time, extraction results, and policy version. Persist a result immediately after each external call, then continue to the next query. On resume, skip completed keys and retry only eligible unfinished work. Keep the existing upper bounds as defaults: two search batches per job (initial plus one supplement), at most two queries in a batch, and four paid Tavily requests per job across search, retries, and extraction. Every request also has a bounded attempt count. Configuration may lower these caps but not remove the finite limit.

Apply a preflight credit reservation as well as the request-count cap: under current Tavily pricing, Search reserves 1 credit for basic/fast/ultra-fast and 2 for advanced; Extract reserves 1 for basic or 2 for advanced per request. Cap the default job reservation at 8 credits, which bounds the existing maximum of four requests even if all use advanced depth. Use actual provider usage for reporting, but do not treat a zero Extract usage field as proof that a request was free: Tavily reports zero until five successful URL extractions have accumulated. These estimates are a safety cap; provider-reported usage remains the billing source of truth.

This takes advantage of the existing JSON checkpoint and job lease model without a database migration. Checkpoint fields remain versioned and optional so older jobs can still resume.

### 4. Separate transport fallback from evidence-recall fallback

After a call error, apply the error policy above. After successful calls, merge and deduplicate all retained results and run the existing scope, date, source, and evidence-coverage gates. Only an evidence-coverage failure may trigger a supplement:

1. Use the missing focus/claim to ask the planner/reviewer for one narrower or differently phrased query, not a synonym-only repeat.
2. Prefer `basic` for ordinary initial discovery; use `advanced` when a specialty/high-precision plan or a targeted supplement warrants the additional relevance and cost. Set search depth explicitly and keep `auto_parameters` disabled so an implicit depth change cannot double credit usage.
3. Call Extract only when a relevant URL is already known and its search snippet lacks the fact needed for a decision. Do not extract every result by default. Keep `extract_depth=basic` and the current small URL cap unless the missing evidence specifically requires tables or embedded content. Tavily documents basic Extract as 1 credit per 5 successful URLs and advanced as 2 credits per 5; usage may report zero before the threshold. For a conservative per-job budget, reserve one credit per basic Extract request and separately record provider-reported credits and successful URL count. See [Tavily Extract API](https://docs.tavily.com/documentation/api-reference/endpoint/extract).
4. Re-run the same evidence and quiz-quality checks after merging the supplement. If an option remains unknown, the candidate question is replaced; the remaining material is not treated as a counterexample.

For freshness, distinguish Tavily's cached-copy age from the user's requested source time range. A 434 fallback can remove the cache-age constraint only when source-date and application scope checks still prove the user's requirement. Never silently widen an explicit version/date window or substitute an old saved topic for a current request.

### 5. Keep the LangChain integration bounded and preserve needed API controls

The official `langchain-tavily` integration exposes Tavily as an agent tool with a useful set of search arguments; its documented invocation contract is aimed at tool calling and does not expose every control the current job pipeline uses, including the exact `max_age_hours`/Extract path and the `include_usage` accounting needed for cost attribution. Thus this change should not replace the current adapter with an autonomous Tavily agent or add the package solely to wrap existing HTTP calls.

Keep LangGraph for explicit state and route control, and LangChain structured model calls for planning/search-term reformulation and evidence assessment. If a later input route needs tool calling, expose a narrow `TavilySearch` tool backed by the same policy service, constrain its arguments and call count, and preserve the same checkpoint and evidence gates. Any adoption of `langchain-tavily` must first verify it can return all fields needed by the evidence and accounting contract. See [LangChain Tavily integration](https://docs.langchain.com/oss/python/integrations/tools/tavily_search).

### 6. Reuse evidence only after scope and freshness validation

Saved topic evidence can avoid new Tavily calls only if its normalized topic scope, version constraints, and freshness policy satisfy the new job. Reuse still passes through current deduplication, source-date, coverage, and per-option verification. Model knowledge may generate search clues and candidate counterexamples; it cannot become a published fact until the evidence bundle contains a source passage that supports it.

### 7. Observe costs without logging user content

Associate request depth, batch/phase, attempt, status category, elapsed time, provider credits when returned, extraction count, and whether the request was a fallback with the generation job. Do not log API keys or raw user prompts/search text. Use these metrics to compare pass rate, time-to-completion, fallback frequency, and cost before changing default depth or budget values.

## Risks / Trade-offs

- **Fallback increases latency and spend** → preserve hard per-job search/query/extract limits, honor `Retry-After`, and escalate to advanced search only for a specific evidence gap.
- **Removing `max_age_hours` returns insufficiently fresh content** → keep the application date/scope gate authoritative and fail closed for freshness-sensitive requests without dated evidence.
- **Checkpoint payload grows with raw passages** → reuse existing passage/result caps, store normalized fields only, and version the checkpoint shape.
- **Paths can still drift if one bypasses the shared policy** → keep worker entry points thin and add parity coverage that runs the same outcomes through quiz-v2 and LangGraph.
- **The LangChain wrapper may evolve or omit accounting fields** → retain the adapter boundary and make wrapper adoption conditional on a compatibility check against the complete result contract.

## Migration Plan

1. Add the shared policy and versioned checkpoint support while keeping `generation_graph_enabled` unchanged.
2. Route quiz-v2 and LangGraph search through the same policy; retain support for existing checkpoint data and persisted topics.
3. Enable the new search policy for both paths. Existing question-generation rules and API contracts remain unchanged.
4. Compare Tavily credits, retry/fallback counts, generation completion rate, and quality-gate outcomes on a representative set of general-topic requests. Adjust configurable caps only after reviewing those measurements.
5. Roll back by deploying the prior worker version or restoring the prior policy version. New checkpoint fields are additive; jobs already using them must be allowed to finish with a compatible worker or be deliberately retried under the prior code.

## Open Questions

None. Numeric per-request caps remain implementation configuration constrained by the existing job-level budget and the finite limits in the spec.
