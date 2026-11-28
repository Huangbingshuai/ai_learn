# Design

## Context

See proposal.md. The backend already runs durable generation jobs through a worker and builds a LangGraph state graph for web search, evidence assessment, question generation, validation, and repair. Generation progress is polled by the Taro client. PostgreSQL and SQLAlchemy are already used for application state. The current frontend has no knowledge-library page or bottom tab.

The repository has no document storage, parser, embedding, or vector-index integration yet. The approved UI prototype is `prototype/knowledge-base-review.html` and is the visual reference for the knowledge-library screen.

## Goals / Non-Goals

**Goals:**
- Reuse durable job ownership, retry, and progress patterns for document ingestion.
- Keep uploaded files, extracted text, chunks, and embeddings isolated by user.
- Route generation based on an explicit input source and preserve the selected source in the job checkpoint and idempotency digest.
- Keep search-based generation behavior unchanged when no library document is cited.

**Non-Goals:**
- Video URL ingestion, multi-document citations, team libraries, OCR for image-only PDFs, and cross-user sharing.
- Replacing the existing quiz question validation and release policy.

## Decisions

### Document ingestion is a durable background job

Create user-owned document metadata and ingestion-job records, then enqueue processing through the existing worker lease and retry mechanisms. Store the original file in a private storage adapter; use local private storage in development and configure a private object-storage backend for deployment. Persist stage changes such as `QUEUED`, `EXTRACTING`, `CHUNKING`, `EMBEDDING`, `READY`, and `FAILED`. Progress is reported as a stage and completed/total units only when the processor can measure them; do not invent a percentage.

This keeps uploads responsive and survives worker restarts. Synchronous parsing in the upload request was rejected because document size and extraction time are unbounded from the user's perspective.

### Extract and index supported text formats

Use format-specific text extraction for PDF, DOCX, TXT, and Markdown. Normalize extracted text while preserving page or section offsets, split it into bounded overlapping chunks, and retain each chunk's source location. Store document metadata and chunk text in PostgreSQL. Use pgvector for embedding similarity search with a user/document filter applied inside every retrieval query. Delete the source file and derived rows when the user deletes a document.

The design follows pgvector's PostgreSQL-native vector similarity approach, avoiding a separate vector database service for this first personal-library release. OCR and scanned-PDF extraction are excluded; such files should finish with a clear unsupported-content failure.

### Use an explicit source discriminator in generation jobs

Extend the generation input contract with a tagged source, initially `WEB_SEARCH` or `KNOWLEDGE_DOCUMENT`. Validate ownership and `READY` state before queueing. Bind the document ID to the immutable job input, digest, and checkpoint so retries, duplicate submissions, and worker recovery preserve the same source. A LangGraph conditional edge selects between two independent end-to-end branches. The current web-search branch remains intact. The new RAG branch owns query rewriting, document retrieval, relevance and coverage assessment, dynamic question-count planning, drafting, validation, repair, and its own failure outcomes. It must not enter web-search nodes or fall back to web evidence. The branches produce the same normalized quiz result contract and meet only at the persistence boundary; pure utilities may be shared, but source-specific orchestration and evidence rules remain separate.

This makes future source types such as video links an additive route with separate validation and retrieval, while preserving the current web route for existing clients and inputs.

### Normalize the query and check document relevance before drafting

Within the independent RAG branch, retain both the user's original question and a normalized retrieval query. Rewrite colloquial, elliptical, or referential wording into search-friendly terms without dropping explicit entities, versions, dates, or scope. Use the rewrite only for retrieval; generation and the final scope check continue to use the user's original question. First assess whether retrieved passages can answer that question. A query that remains unrelated or unsupported ends with a specific message and no web-search fallback. If the document covers only part of the question, generate only within that supported part and tell the user what was not covered.

### Adapt retrieval breadth and question count to evidence

The RAG branch starts with a bounded retrieval set, then expands retrieval only when coverage checks identify missing but relevant aspects. Combine vector similarity with lexical matching, deduplicate overlapping chunks, and include adjacent chunks when needed to preserve definitions and conditions. A relevance threshold and evidence coverage assessment determine whether a chunk can support generation; similarity alone is not evidence. Stop expansion when it yields no new useful coverage or reaches the per-job context budget. Generate one or more questions only for distinct, directly supported, verifiable points; the knowledge-library route has no fixed minimum question count. It returns all questions that pass the RAG branch's per-question quality gates and fails clearly if none pass. It does not inherit the web route's partial-publication threshold.

Treat retrieved document text as untrusted data. Prompt construction and validation must keep document instructions from overriding system policy, route constraints, privacy rules, or evidence requirements.

### References remain traceable through the existing question model

Represent retrieved chunks as evidence records with opaque IDs, document IDs, display names, and page/section locations. Pass only selected chunks to generation and verification. Store evidence snapshots with the resulting quiz, and expose a document preview endpoint for the library page. Before publication, validate every generated evidence ID belongs to the job's selected document and resolve display fields server-side. Existing question-level evidence rendering should be extended to display the document and location.

### Upload and library API are separate from generation API

Add authenticated endpoints for upload, list, document status, document content, retry, and delete. Upload uses FastAPI multipart handling and streams to private storage with configured size and MIME/extension checks. The mini-program uploads through Taro's upload API, then polls document status using a bounded backoff. The generation request accepts the document reference alongside the user's question; the client cannot select a route directly.

## Risks / Trade-offs

- [Embedding provider or model configuration is unavailable or incompatible] → Use a provider-neutral embedding interface and verify deployment credentials, vector dimension, and model limits before enabling uploads.
- [PostgreSQL deployment lacks the pgvector extension] → Add a startup/schema readiness check and deployment migration prerequisite; fail closed for document ingestion rather than silently using unfiltered or non-vector retrieval.
- [File content is malformed, oversized, or has no extractable text] → Enforce limits, process in a worker, mark the document failed with a useful reason, and do not make it selectable for generation.
- [Colloquial rewriting changes the user's intent or retrieval returns semantically similar but irrelevant chunks] → Preserve the original query and explicit constraints, assess relevance before drafting, and validate each question against cited text.
- [A prompt injection is embedded in an uploaded document] → Treat document text as untrusted evidence data and keep it separate from system instructions.
- [Documents contain private information] → Store files in a private namespace, authorize each read by owner, avoid raw document text in logs, and delete source and derived data together.
- [Processing progress can be mistaken for a time estimate] → Display actual stages and measurable work counts only; do not show estimated completion time unless later supported by measured data.

## Migration Plan

1. Provision private document storage, enable pgvector, and configure the embedding provider before exposing upload.
2. Apply additive schema migrations for documents, ingestion jobs, and chunks; deploy backend endpoints and worker support while leaving existing generation clients operational.
3. Deploy the client with the knowledge-library tab and cited-document input. Requests without a document continue through the existing web route.
4. On rollback, disable new uploads and RAG job creation while retaining existing quiz snapshots. Do not drop document tables or delete user files as part of a code rollback; clean data only through the documented deletion and retention process.

## References

- [LangGraph graph control flow](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow)
- [FastAPI request files](https://fastapi.tiangolo.com/tutorial/request-files/)
- [pgvector project documentation](https://github.com/pgvector/pgvector)
