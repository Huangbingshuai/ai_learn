# Design

## Context

The content API returns extracted document text. PDF and DOCX already use MinerU, whose ZIP response contains the selected Markdown and referenced image members. Markdown, TXT, and other text formats are processed as text documents. The mini-program uploads one document per selection.

## Goals / Non-Goals

**Goals:**

- Display images extracted by MinerU from PDF/DOCX in the same order as surrounding text.
- Store those images as private OSS assets, scoped to their owner and source document.
- Keep TXT and Markdown uploads and previews text-only, without a separate image-selection flow.
- Preserve extracted text and RAG chunks if an image is absent, corrupt, or cannot be stored.

**Non-Goals:**

- Process, upload, resolve, or render Markdown image references.
- Generate image captions, embeddings, or visual RAG evidence.
- Add standalone image documents, ZIP uploads, or a later image-supplement flow.
- Change document formats, MinerU configuration, RAG routing, or question-generation behavior.

## Decisions

### Preserve PDF/DOCX image placement as preview blocks

Keep extracted text and knowledge chunks unchanged. For PDF/DOCX only, parse MinerU image references into ordered text and image preview blocks. Retain the existing `content` string during the API transition. The mini-program uses its native `Image` component for image blocks and selectable text for text blocks.

### Keep Markdown and TXT text-only

The file picker selects exactly one supported document. Markdown remains a regular document: its text is extracted, previewed, and indexed as before. Markdown image syntax is preserved as text and never causes image file selection, OSS upload, placeholder creation, or image rendering. TXT remains text-only as well.

### Store extracted document images separately

Associate each MinerU image with its document using a database record containing the normalized source reference, private OSS object key, media type, byte size, and ordering/reference metadata. Do not store signed URLs or inject temporary image URLs into extracted text or RAG chunks. Normalize archive paths and enforce count, MIME, per-image, and aggregate-size limits before storage writes. Ignore unreferenced ZIP members.

### Reuse the question-image OSS bucket with a separate namespace

Store document images in the existing `ai-learn-question-images-hb` bucket using the current OSS endpoint and credentials. Use the exclusive `knowledge-document-images/` key prefix, separate records, and separate validators from `question-illustrations/`. Validate document ownership before signing, never return object keys or stable public URLs, and delete only registered objects owned by that document. Question illustration storage and cleanup remain unchanged.

### Let image failures degrade per image

Missing references, corrupt archive members, and individual image-upload failures must not remove successfully extracted text or fail document chunking and RAG indexing. Cleanup is retriable and idempotent; deleting a document revokes preview access before object cleanup is retried.

### Keep preview access owner-scoped

The content API first verifies ownership and readiness. PDF/DOCX previews receive short-lived signed image URLs for their associated assets. TXT/Markdown previews return one text block, even if their text contains Markdown image syntax.

## Risks / Trade-offs

- MinerU ZIPs may contain malformed or unexpectedly large image members → Enforce safe archive paths, count, MIME, per-image, and aggregate limits before writing; isolate failures to the affected image.
- Signed OSS URLs may expire while a preview is open → Refresh preview data when image display fails and keep URL lifetimes bounded.
- A document may be removed while OSS cleanup is unavailable → Remove its access and association immediately, then retry deletion only for its registered keys under `knowledge-document-images/`.
- Both features share a bucket → Keep distinct prefixes, validators, records, and cleanup paths; leave question-illustration objects untouched.

## Migration Plan

1. Add image-asset persistence and use the existing OSS bucket without changing existing document records.
2. Preserve MinerU PDF/DOCX images for newly processed documents; keep Markdown/TXT text-only.
3. Clean registered image assets when their document is deleted. Existing documents need no automatic reprocessing.
4. Roll back image-block rendering and PDF/DOCX image extraction while continuing to serve the existing `content` field; retain cleanup tooling until outstanding assets are removed.
