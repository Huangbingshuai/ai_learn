# Design

## Context

See proposal.md for the motivation and specs for user-visible behavior. The current RAG job requires a non-empty question, runs query rewriting and vector retrieval, then sizes its candidate set from retrieved supported points. Its worker graph persists completed quizzes through the same publication path used by the question bank. The current model and validation limits are 12 questions for RAG, with shared quiz schemas and review contracts also bounded by that limit.

Knowledge documents already have owner-scoped ordered chunks with source locations. Generation jobs have a JSON checkpoint that survives worker retries, and the frontend polls generation phases. The implementation must keep the selected document bound to the job, avoid the web-search graph, retain evidence provenance, and keep existing topic and targeted-RAG question limits unchanged.

## Goals / Non-Goals

**Goals:**

- Automatically route document-backed requests to focused retrieval or whole-document study, with an empty question selecting whole-document study directly.
- Cover all processed document chunks in whole-document mode while keeping analysis bounded and every generated question traceable to its supporting chunk.
- Allow up to 24 verified questions only in whole-document mode and publish the verified actual count.
- Resume the selected mode after retries and publish through the existing quiz and question-bank path.

**Non-Goals:**

- Adding a user-facing mode selector or changing the existing web-search generation route.
- Changing the focused RAG route's retrieval policy, question cap, or evidence boundary.
- Reprocessing uploaded files, changing document formats, or adding a new vector database.

## Decisions

### Route by persisted study scope inside the RAG job

Keep `source=RAG` as the external source. When the question is empty, mark the job `WHOLE_DOCUMENT` without a classifier call. For non-empty input, classify it as `FOCUSED` or `WHOLE_DOCUMENT` before entering either RAG subgraph. Persist the result with the existing job checkpoint together with the document ID and original input. Reuse that decision on retries and idempotent requests; legacy RAG jobs without a stored scope continue through focused retrieval.

An invalid or low-confidence classifier result defaults to `FOCUSED` so uncertain wording does not silently broaden a specific study request. A transient classifier provider failure follows normal retryable job failure handling; it must never switch to web search. Keep the original user input intact and use the classifier only to choose the subroute.

**Alternative considered:** Add a user-selected mode control. Rejected because the user asked for automatic recognition without a manual switch.

### Keep the focused retrieval graph and add a separate whole-document graph

The focused branch retains query rewriting, document-scoped vector retrieval, relevance assessment, evidence expansion, and existing generation/review steps. The whole-document branch skips similarity-based retrieval. It reads all ready, owner-scoped document chunks in source order, analyzes them in bounded batches, and builds a coverage plan that retains each concept's chunk IDs and source locations. It then selects distinct, high-value points across the document and generates questions against those bound evidence records.

Use bounded batches and a merge step instead of placing the entire document into one model prompt. This makes long documents processable while allowing the planner to account for all chunks. Deduplicate concepts and prefer coverage across sections when more than 24 eligible points exist. If any batch cannot be analyzed, do not claim full-document coverage; retry within the job budget or return a clear failure.

**Alternative considered:** Increase top-k until it approaches the full document. Rejected because retrieval ranking can still omit sections and does not establish whole-document coverage.

### Scope question-count limits to the selected route

Pass an explicit route-specific question limit through candidate generation, structure validation, and blind review. Whole-document mode may generate 1–24 questions based on distinct supported points; publish the passing questions only, with no six-question floor. Keep focused RAG at its current 12-question ceiling and leave TOPIC/web generation rules unchanged. Raise shared data-shape capacity only as needed to represent 24 questions; enforce the smaller limit at the route boundary for all other generation modes.

When fewer than 24 concepts pass review, publish the actual count. When no question passes, fail without creating a quiz. When more than 24 concepts qualify, select a diverse subset rather than producing duplicates or extending the cap.

### Preserve source evidence and document instruction isolation

Represent every whole-document evidence item with its existing document ID, chunk ID, source location, and excerpt. Bind generated question and takeaway citations to those items before review. All document text, including text that looks like instructions, remains untrusted study material. The classifier receives only the user request needed for scope selection; it does not follow instructions embedded in the document.

### Reuse publication and expose real processing stages

Send verified whole-document results to the same normalized publication method used by focused RAG so the question bank, answer snapshots, and actual question counts remain consistent. Reuse the existing generation progress surface and report real phases for reading/planning, generating, and verifying. Persist enough checkpoint data to avoid repeating completed batches and keep the mode stable after interruption.

No separate quiz persistence model or document-processing pipeline is needed. The job checkpoint can hold the route decision and coverage progress; verify schema limits before deciding whether any database migration is necessary.

## Risks / Trade-offs

- **Classifier may mistake a broad-sounding focused question for a whole-document request** → Preserve original input and use focused mode when confidence is low; add regression cases for broad wording and explicit scope constraints.
- **Long documents can increase provider calls and latency** → Bound batch size, deduplicate coverage points, stop at 24 questions, and checkpoint completed work.
- **A section may be missed during batch planning** → Track processed chunk ranges and coverage by source section; do not report success if required chunks were skipped.
- **A higher question count can magnify weak questions** → Keep per-question validation and evidence review; partial output remains limited to questions that pass.
- **Changing shared schema limits could affect other routes** → Apply route-specific caps at generation and validation boundaries and add tests proving non-full-document paths remain capped at 12.
