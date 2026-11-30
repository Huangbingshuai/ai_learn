# Design

## Context

See proposal.md for motivation and specs/rag-source-images/spec.md for behavior. RAG uses a separate LangGraph, but the worker currently sends every source through the same `enrich_quiz` function before publication. RAG question citations identify evidence IDs; evidence includes document name, location, chunk index and text. PDF/DOCX image assets and their generated semantic captions already exist in private OSS and the knowledge-image tables. The current quiz JSON and answer snapshots already retain stable illustration references, while the mini-program renders illustrations in a shared square slot.

## Goals / Non-Goals

**Goals:**
- Branch image enrichment by the generation job's source so only RAG skips AI image generation.
- Reuse only document images that can be unambiguously connected to a question's cited evidence.
- Resolve and sign private source images for the document owner when a quiz or historical question is read.
- Preserve the existing illustration frame and alignment, adding a compact source line below it.

**Non-Goals:**
- Change AI illustration generation for TOPIC, VIDEO, or WEBPAGE.
- Generate, edit, copy, or re-upload RAG source images.
- Add image-based retrieval, change document processing, or use a source image as evidence for a question that does not cite it.
- Change question selection, quality review, or RAG routing.

## Decisions

### Verify official documentation before implementation

Checked the Alibaba Cloud [Python OSS presigned-download documentation](https://help.aliyun.com/en/oss/developer-reference/python-download-using-a-presigned-url) on 2026-11-30. It documents `Bucket.sign_url('GET', object_name, expires, slash_safe=...)` for private object reads. This repository locks `oss2` 2.19.1; the existing `sign_document_image` helper already owns URL signing and uses `slash_safe=False`. Reuse that helper instead of adding a second signer or changing established URL escaping. For mini-program rendering and loading, follow the existing project implementation and styles; do not introduce a new component or API for this change.

### Branch at the shared publication boundary

Read the generation job's persisted source and document ID before optional enrichment. For `RAG`, run a source-image attachment path and never invoke `select_question_illustrations` or the image-generation provider. For `TOPIC`, `VIDEO`, and `WEBPAGE`, keep the existing enrichment path unchanged. Continue performing image work outside the quiz publication transaction, then persist the completed quiz JSON as today.

Alternative considered: place RAG-specific image handling inside each RAG graph. The shared publication boundary already owns cross-source quiz enrichment and publication; a single route-aware branch avoids duplicating persistence behavior across focused and whole-document subroutes.

### Associate images from indexed captions without adding a schema migration

At publication, use the RAG evidence passed to the publisher and load the selected owner's document image assets and caption records. Match a caption to evidence text only when the normalized caption is present in that evidence text and identifies one source reference in the selected document. Associate candidates to a question only through its validated `evidenceIds`; process questions and their evidence in stable order, assign at most one image to a question, and consume each source reference at most once in the quiz. Do not apply the AI-image ratio to source images. If a caption is absent, truncated, duplicated across images, or otherwise ambiguous, leave that image unused.

This uses the existing caption text that document processing inserts into retrieval chunks, avoids exposing image object keys to models, and supports existing indexed documents without rebuilding their chunks. A new chunk-to-image table or JSON column would make the association explicit but require a schema migration and an existing-document backfill; defer that unless real documents show caption matching cannot meet the observable contract.

### Store a stable, owner-scoped source reference in quiz snapshots

For a reused image, store a discriminated reference in the question JSON containing the document ID, normalized image source reference, and the document title and evidence location captured at generation time. Do not persist a signed URL or raw OSS object key in the quiz or answer snapshots. During attempt, receipt, mistake-book, and history projection, resolve the image asset using the authenticated user ID plus document ID and source reference, then use the existing private document-image signer. Keep generated illustration object references on their current path.

Alternative considered: copy every source image into the question-illustration namespace. Copying duplicates private assets, adds storage and cleanup responsibilities, and weakens the source relationship; resolving the original asset keeps access under existing document ownership checks.

### Extend the existing illustration response and view

Add optional source text to the illustration response. Construct it from the stored document filename and evidence location, and render it as a small, subdued line below the image. Keep the existing `question-illustration` frame, size, and horizontal boundary shared with the stem and options. The image and source line are hidden together if signing or loading fails.

Alternative considered: render source attribution inside the question explanation or evidence panel. That separates the source label from the reused image and would not satisfy the requested small caption adjacent to the image.

## Risks / Trade-offs

- Exact caption matching can omit images when text chunking truncates a caption → Fail closed without affecting the question; test unique, duplicate, and truncated caption cases.
- A document may be deleted after a quiz snapshot is created → Resolve the stable reference at read time and hide the image if its asset no longer exists.
- Multiple questions may cite the same evidence image → Assign it to the first eligible question in deterministic order and never duplicate it in the group.
- Existing illustration response typing currently expects PNG → Permit the validated image media types stored by the document-image pipeline while preserving generated PNG behavior.
- Historical snapshots may contain only generated illustration refs → Keep the existing generated-reference projection path backward compatible.

## Migration Plan

No database migration or image backfill is planned. New source references are additive fields in quiz JSON and answer snapshots. Deploy the route-aware worker and owner-scoped response projection with the client caption rendering. On rollback, old clients can ignore the optional source field; retain existing document image assets and quiz snapshots, and restore the previous worker projection without deleting referenced images.
