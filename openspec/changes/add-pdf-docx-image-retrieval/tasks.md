# Tasks

## 1. Multimodal caption service and limits

- [x] 1.1 Add validated settings for caption provider/model credentials, request timeout, image-count/size limits, concurrency, and request rate; verify configuration tests cover missing credentials, invalid limits, and secret redaction.
- [x] 1.2 Implement an isolated multimodal caption client that accepts validated MinerU image bytes and bounded context; verify unit tests cover successful captions, malformed responses, timeouts, and provider errors without leaking image bytes or secrets in logs.
- [x] 1.3 Add a concise, grounded caption prompt and response validation; verify tests reject empty/oversized responses and retain image labels or chart relationships when present.

## 2. Retrieval-only document enrichment

- [x] 2.1 Map MinerU normalized image references back to their section/page markers and bounded neighboring text; verify fixtures cover repeated, missing, ambiguous, and unmapped references without attaching a caption to the wrong location.
- [x] 2.2 Build retrieval-only enriched sections that insert successful captions at the image location while preserving the original sections for preview; verify unit tests show preview text remains byte-for-byte unchanged and chunk locations remain correct.
- [x] 2.3 Add image enrichment and chunking tests for PDF/DOCX including empty, corrupt, oversized, unreferenced, and partially failing image sets; verify a failed image does not remove text or other successful captions.
- [x] 2.4 Verify Markdown/TXT image syntax remains plain indexed text and never invokes the caption client or remote fetches.

## 3. Worker and processing progress

- [x] 3.1 Integrate caption analysis between MinerU extraction and chunking for PDF/DOCX only, then embed enriched chunks while storing unchanged preview content; verify worker tests assert retrieval chunks include captions but preview and OSS image associations remain unchanged.
- [x] 3.2 Make caption work resumable and idempotent across worker lease expiry/retry, and clear stale caption state when extraction is replaced; verify retry tests do not duplicate captions or stale descriptions.
- [x] 3.3 Report `ANALYZING_IMAGES` with actual completed/total image units, refresh the worker lease during caption calls, and preserve per-image failure isolation; verify stage/progress tests cover zero images, partial success, and unavailable caption configuration.
- [x] 3.4 Update API progress weighting and the mini-program processing label for `ANALYZING_IMAGES` while retaining the existing document status enum; verify API and frontend tests show monotonic real progress and a clear image-analysis label.

## 4. Retrieval behavior

- [x] 4.1 Verify enriched chunks participate in both vector and lexical retrieval for image-specific questions, retain document/page/section attribution, and never contain OSS URLs, object keys, or raw image payloads.
- [x] 4.2 Verify RAG retrieval remains owner- and selected-document-scoped and that documents with no successful image captions still retrieve their original text correctly.
- [x] 4.3 Add a focused integration fixture using a PDF or DOCX with a chart/diagram and nearby explanatory text; verify a query about visual content returns the associated chunk and the source location.

## 5. Existing document index rebuild

- [x] 5.1 Add a dry-run and resumable bounded-batch operation to enqueue existing READY PDF/DOCX documents through the normal processing worker; verify dry-run counts, format filtering, batch limits, and duplicate-enqueue protection.
- [x] 5.2 Verify backfill preserves owner scoping, existing preview access, and private OSS image associations while replacing stale chunks atomically or safely retrying after interruption.
- [x] 5.3 Document rollout, pause/resume, monitoring, and text-only rollback steps; verify the documented commands and required caption configuration match the implemented backfill operation.

## 6. Cross-layer acceptance

- [x] 6.1 Run the backend and frontend validation suites for the new paths and verify PDF/DOCX caption retrieval, per-image degradation, progress display, and unchanged Markdown/TXT handling together.
- [x] 6.2 Run a controlled real-provider acceptance on representative PDF and DOCX files; verify captions are grounded, searchable through the selected-document RAG route, and do not alter the user's preview content.
