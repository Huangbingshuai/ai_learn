# Tasks

## 1. Automatic source classification and job contract

- [x] 1.1 Add generic single-URL parsing and canonicalization after knowledge-document and video classification; preserve optional surrounding learning text, default URL-only requests to whole-page scope, reject multiple webpage URLs, and keep recognized unsupported video platforms on the video error path. Verify with classifier tests for ordinary URLs, malformed URLs, multiple URLs, supported videos, and unsupported video hosts.
- [x] 1.2 Extend job creation to assign server-selected `WEBPAGE`, bind normalized URL and learning scope into the idempotency digest and checkpoint, and preserve document-reference precedence. Verify API tests for source selection, identical-request reuse, changed-input conflict, and unchanged TOPIC/RAG/VIDEO routing.

## 2. Durable source and worker compatibility

- [x] 2.1 Add `WEBPAGE` to source constraints, phase/status models, and source-specific rule versioning through an additive migration. Verify migration tests preserve existing TOPIC, RAG, and VIDEO rows and checkpoints.
- [x] 2.2 Include WEBPAGE in active-job lookup, queue dispatch, worker lease/retry handling, and current-job/status projection. Verify worker tests for dispatch, restart recovery, retry, expiry, and the rule that webpage failures never dispatch to another source graph.

## 3. Safe webpage retrieval and extraction

- [x] 3.1 Extend the existing `TavilySearch.extract` adapter with a single-page operation that preserves full `raw_content`, title, requested URL, failed-result state, and usage; support no-query full-page extraction plus basic/advanced depth without passing results through the search graph. Verify tests cover payloads, partial failures, empty content, and credit reporting.
- [x] 3.2 Add a local static-HTML fallback using bounded HTTPX fetching and Trafilatura only when the Tavily path cannot provide usable public page content. Validate URL scheme/credentials, non-public destinations, each redirect, response size, and timeouts; pin a version compatible with Python 3.12 and 3.13. Verify tests cover DNS rebinding controls, private/local IPv4/IPv6, redirects, HTML fixtures, challenges, oversized bodies, and transient failures.

## 4. Isolated webpage graph and evidence-backed quiz generation

- [x] 4.1 Add a separate WEBPAGE LangGraph branch that calls Tavily Extract first, permits one bounded advanced extraction retry and at most one guarded local fallback, then prepares evidence, plans/generates questions, and reviews quality. Publish only through the existing normalized result boundary. Verify graph tests demonstrate it does not call search, RAG, or video nodes and publishes only 1–24 distinct questions supported by page evidence.
- [x] 4.2 Extend evidence models and validation with a `webpage` source type that binds each evidence ID to the fetched page URL, title, and cited excerpt. Verify malformed, foreign-page, unsupported-source, and uncited-answer candidates are rejected, while valid citations survive quiz and record serialization.
- [x] 4.3 Persist only bounded temporary extraction/checkpoint data during resumable work, clear full page text after publication or terminal expiry, and exclude page bodies from logs. Verify recovery reuses the same URL/evidence checkpoint and cleanup tests cover success, failure, and expiry.

## 5. Mini-program progress, failures, and citations

- [x] 5.1 Extend API/client source and phase types for WEBPAGE, add accurate fetch/extraction labels, and show elapsed time without the current estimated percentage for webpage jobs. Verify UI tests show the actual phase and no unsupported completion percentage.
- [x] 5.2 Add webpage-specific failure messages with the paste-text alternative, preserve the existing input field without adding a route selector, and display the page link plus cited excerpt in answer and history evidence views. Verify UI tests cover readable evidence, inaccessible pages, unsupported content, insufficient evidence, and transient retry states.

## 6. Integration and operational guidance

- [x] 6.1 Document supported input behavior, public-page restrictions, Tavily URL transmission and credit usage, advanced/local fallback limits, retryable errors, and extraction configuration in backend guidance. Verify documented setup and configuration names match the implementation.
- [x] 6.2 Run the backend and frontend regression suites and a focused end-to-end matrix for TOPIC, RAG, VIDEO, and WEBPAGE inputs, including source precedence, page SSRF rejection, idempotency, evidence display, and dynamic question counts; record any environment-dependent cases and their results.
