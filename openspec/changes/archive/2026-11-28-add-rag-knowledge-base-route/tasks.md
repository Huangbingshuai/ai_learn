# Tasks

## 1. Storage and document data model

- [x] 1.1 Define upload limits, accepted MIME/signature checks, parser and embedding provider configuration; verify settings reject invalid values and deployment prerequisites are documented.
- [x] 1.2 Add additive Alembic tables for user documents, durable ingestion jobs, and source chunks with pgvector embeddings; verify migrations apply and downgrade safely on an empty test database.
- [x] 1.3 Add private document storage adapter and development storage configuration; verify uploaded bytes remain outside public/static paths and are retrievable only through owner-authorized service methods.

## 2. Document ingestion and library APIs

- [x] 2.1 Add authenticated upload/list/status/content/delete endpoints; verify owner isolation, unsupported/empty/oversized rejection, and content previews for each supported format.
- [x] 2.2 Add PDF, DOCX, TXT, and Markdown extraction with page/section location metadata, bounded chunking, and empty-text handling; verify malformed and scanned-only files end in a clear failure state.
- [x] 2.3 Add durable worker processing for extraction, chunking, embeddings, retry, and cleanup; verify a worker restart resumes work and exposes actual stages and measurable progress.
- [x] 2.4 Add user-filtered pgvector retrieval and document deletion cleanup; verify retrieval never returns another user's chunks and deletion removes source and derived data.

## 3. Source-routed generation

- [x] 3.1 Extend the generation API schema and idempotency digest with a tagged source and optional document ID; verify legacy topic requests preserve current web-search behavior.
- [x] 3.2 Add a complete independent LangGraph RAG generation branch beside the existing web-search branch; verify cited requests complete RAG-specific retrieval, evidence assessment, drafting, and validation without entering web-search nodes, and retries preserve the branch.
- [x] 3.3 Add faithful retrieval-query rewriting and a document relevance gate; verify colloquial queries preserve explicit scope and unrelated questions fail without invoking web search.
- [x] 3.4 Add hybrid retrieval, chunk deduplication/context expansion, evidence coverage checks, and bounded adaptive retrieval; verify expanding retrieval stops when it yields no new useful evidence.
- [x] 3.5 Reuse existing per-question quality gates while adapting RAG output count to supported distinct points; verify a small set of valid questions can be returned without applying the web route's minimum-count threshold, and no unsupported question is published.
- [x] 3.6 Treat retrieved document text as untrusted data; verify instruction-like text in a document cannot override route, privacy, or evidence constraints.
- [x] 3.7 Persist document evidence snapshots and render document name plus page/section references in question evidence; verify a completed quiz remains reviewable after the source document is deleted.

## 4. Taro client and UI

- [x] 4.1 Add the knowledge-library bottom tab and page using the approved prototype; verify list, upload, processing, failure, retry, deletion, and content-preview states in the mini-program.
- [x] 4.2 Add mini-program document upload and bounded status polling; verify stage and progress updates reflect API data and resume after leaving and reopening the page.
- [x] 4.3 Add one-document selection to the quiz input and show the selected citation; verify unavailable documents cannot be selected and referenced submissions cannot silently use web search.
- [x] 4.4 Display RAG document references in generated question explanations; verify the source name and page/section match the server evidence snapshot.

## 5. Integrated verification and operations

- [x] 5.1 Verify migration, worker recovery, per-user isolation, all supported file formats, upload limits, and document deletion end to end in the configured PostgreSQL/pgvector environment.
- [x] 5.2 Verify both generation routes end to end: uncited input follows web search; cited input follows RAG only; insufficient RAG evidence fails clearly; published questions retain citations.
- [x] 5.3 Document object-storage provisioning, pgvector enablement, embedding configuration, retention/deletion behavior, and rollback procedure; verify a fresh deployment can complete the documented setup.
