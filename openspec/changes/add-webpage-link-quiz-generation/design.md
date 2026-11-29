# Design

## Context

See proposal.md for motivation and the delta specs for observable behavior. The backend currently classifies document references as RAG and video URLs before enqueueing; `Worker._generate` dispatches `TOPIC`, `RAG`, and `VIDEO` to separate workflows. Each branch returns normalized topic, quiz, and evidence data to the common publication boundary. `TavilySearch.extract()` already calls Tavily's Extract endpoint, but it currently assumes search-style query chunks and converts them into capped evidence passages; it does not expose a full single-page extraction result for this workflow.

## Goals / Non-Goals

**Goals:**

- Add a `WEBPAGE` source without changing the existing topic, video, or knowledge-library route contracts.
- Keep URL fetching bounded and resistant to server-side request forgery (SSRF), with clear source-aware failures and resumable job checkpoints.
- Make published webpage question evidence traceable to the fetched page, while retaining only the evidence snapshots needed after publication.

**Non-Goals:**

- Browser rendering, arbitrary site crawling, following page links, or downloading PDF/document/video files from a URL.
- Accessing pages that require login, cookies, payment, CAPTCHA, or bypassing an access control.
- Using search or RAG to fill gaps in a webpage's content.

## Decisions

### Classify input deterministically before queueing

Keep source detection in the existing job creation path. Preserve the current precedence for explicit document references and recognized video URLs, then recognize one ordinary HTTP(S) URL as `WEBPAGE`; text without a URL remains `TOPIC`. The text outside the URL is an optional learning question. If the input contains only the URL, use the readable page body as the learning scope. Reject multiple page URLs instead of silently choosing or merging them.

The URL itself is the signal that the user wants to learn that page, so this decision does not require an LLM intent call. Reuse the current video-link classifier first, including its unsupported-platform handling, so a video link cannot fall through to generic webpage fetching. Bind the normalized URL, route, and learning question to the job's idempotency digest and checkpoint.

**Alternative considered:** Ask a model to distinguish website and video intent. URL host classification is deterministic, cheaper, and avoids model uncertainty changing a source with different retrieval and evidence rules.

### Add a separate webpage LangGraph branch

Add a webpage state and compiled graph alongside the existing search, RAG, and video graphs. The branch validates the URL, fetches one page, extracts its main text and metadata, segments that text into page evidence, plans questions from the extracted content, and uses the existing question validation/repair boundary before publication. Reuse source-neutral validators and normalized result types only; do not call search, document-retrieval, or video nodes.

Use separate job phases for page fetch and text extraction, then the existing generation and verification phases. Report those actual phases through the current job status API. Page-fetch or extraction errors stay attached to the `WEBPAGE` job and follow its retryability classification.

For `WEBPAGE` jobs, show actual phase and elapsed time without the current elapsed-time-derived progress percentage, which is not a measurement of page or generation work.

**Alternative considered:** Pass extracted text to the search or RAG graph. That would allow evidence to cross source boundaries and inherit unrelated routing or question-count behavior.

### Reuse Tavily Extract first, with a bounded same-source fallback chain

Extend the existing `TavilySearch` adapter with a webpage-specific single-page extraction result that preserves the URL, title, full `raw_content`, usage, and per-URL failure. Keep the existing search-route `extract()` behavior unchanged; the new webpage method must accept validated HTTP(S) URLs and return the full page result instead of passing it through the current search passage/chunk caps. Do not pass a query to the initial full-page extraction: the official API uses `query` to rerank and return a bounded number of short chunks, which can omit parts of a page. Apply the user's learning scope after extraction in the WEBPAGE graph. Start with `basic` depth; when the API reports extraction failure or the returned content is insufficient, allow one `advanced` Extract attempt, which may improve tables and embedded content at higher latency and credit cost.

If Tavily remains unavailable or cannot extract a publicly accessible static HTML page, make at most one fallback attempt with a local `SafeWebFetcher` and Trafilatura. Accept only HTTP(S), reject URL credentials and non-public destinations, and enforce connection-time validation for resolved IPv4 and IPv6 addresses. Disable automatic redirects; manually follow only a small bounded number, revalidating each target before connecting. Apply connect/read timeouts, response-byte and processing-time caps, and accept only HTML. Do not fetch scripts, images, frames, or linked pages. Never use this fallback to get around login, paywall, CAPTCHA, or other access controls. Both acquisition methods remain inside WEBPAGE and return evidence from the same submitted page; no search, RAG, or video fallback is allowed.

This makes the already-configured Tavily service the normal path and limits direct outbound fetching to a clearly bounded fallback. The local fetcher and extractor remain useful when Tavily's provider path is temporarily unavailable, while its strict destination controls address the additional SSRF exposure.

**Alternatives considered:** Use only a direct HTTPX/Trafilatura reader, which duplicates extraction capability already present in the project and makes every job perform user-directed network access from our backend; use only Tavily, which leaves no recovery path for provider or extraction failures; or render arbitrary pages in a browser, which increases runtime, network surface, and resource use.

### Keep page evidence isolated and short-lived

Represent extracted content as bounded segments with opaque evidence IDs, page URL, title, and relevant text excerpt. The question workflow may use only those segments. Preserve the provider usage count for job accounting. Store a bounded extraction result in the generation checkpoint only as long as needed for retry or recovery; do not put page bodies, submitted URLs with sensitive query parameters, or full model responses in logs. On success, remove the full extraction from the job checkpoint and retain only evidence excerpts referenced by the published quiz. On terminal failure or expiry, clear transient extracted content as part of existing job cleanup.

Use an explicit `webpage` evidence source type with the source URL, title, and cited excerpt; do not overload video timestamp evidence. Extend the evidence response model and the existing answer/record evidence viewer so the user can open the page and inspect the cited excerpt.

Treat all fetched page text and metadata as untrusted input. Prompt instructions must keep page content separate from system instructions, and each answer, distractor judgment, and explanation must pass the existing evidence and quality validators before the common publication step.

**Alternative considered:** Persist the complete page indefinitely with the quiz. Published questions only need their cited evidence snapshots; retaining the whole page increases storage and retention without improving answer verification.

### Extend the durable job source compatibly

Add `WEBPAGE` to the job source constraint and worker dispatch, with a migration patterned after the existing RAG and VIDEO source migrations. Include webpage in current-job lookup, status projection, source-specific rule versioning, and failure handling. Existing rows and checkpoints for `TOPIC`, `RAG`, and `VIDEO` remain valid. The client continues to submit through the existing input field; the server chooses `WEBPAGE` and no user-provided route flag is required.

## Risks / Trade-offs

- [The local fallback is exposed to an internal-address redirect or DNS rebinding] → Validate every redirect and resolved IPv4/IPv6 address at connection time; use a controlled outbound transport or egress proxy so validation and connection cannot use different DNS answers.
- [Tavily Extract consumes paid credits or receives a URL containing private query data] → Bound each job to one basic call and at most one advanced retry, record provider usage, remove known tracking parameters, reject credential-bearing URLs, and avoid logging full URLs.
- [Some pages require JavaScript or return a challenge instead of article text] → Do not execute page scripts or bypass challenges; classify the result and offer paste-text guidance.
- [Page text contains prompt injection or misleading content] → Treat the response as untrusted evidence and require per-question source-grounded verification.
- [Large or slow pages consume worker resources] → Enforce body, text, redirect, time, and existing job-budget limits; checkpoint only bounded extraction data.
- [A new extraction dependency can differ across supported Python versions] → Pin a compatible Trafilatura range in the backend lock and verify the Python 3.12/3.13 support matrix before implementation.

## Migration Plan

1. Add the `WEBPAGE` source enum/check constraint and compatible rule-version/checkpoint fields without rewriting existing job data.
2. Deploy backend URL classification, guarded fetch/extraction, webpage graph dispatch, and common publication support. Unrecognized ordinary themes retain `TOPIC`; recognized videos and document references retain their current routes.
3. Deploy the client phase labels and evidence display using the existing input and job-status flow. The backend remains compatible with clients that send only the current topic field.
4. Verify Tavily basic/advanced extraction, provider partial failures and usage accounting, local-fallback redirect/destination rejection, unsupported content, retry/recovery, idempotency, evidence ownership, and existing-source regression cases before enabling the route.
5. On rollback, stop creating `WEBPAGE` jobs and return a clear temporary-unavailable result for recognized page links. Keep existing quiz/evidence snapshots and source records; do not remove the new source constraint or data while webpage jobs or quizzes remain.

## References

- [LangGraph conditional edges](https://docs.langchain.com/oss/python/langgraph/graph-api#conditional-edges) support routing a workflow through explicit branches.
- [Tavily Extract API](https://docs.tavily.com/documentation/api-reference/endpoint/extract) supports direct URL extraction, `raw_content`, per-URL failures, extraction depth, and optional query-based chunk reranking; its docs describe higher credit use for advanced extraction.
- [HTTPX timeout configuration](https://www.python-httpx.org/advanced/timeouts/) documents connect, read, write, and pool timeouts for the local fallback.
- [Trafilatura Python usage](https://trafilatura.readthedocs.io/en/latest/usage-python.html) documents main-text extraction and structured page metadata from an already-downloaded document.
- [OWASP SSRF Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) describes URL validation, redirect controls, IP validation, and DNS rebinding risks.
