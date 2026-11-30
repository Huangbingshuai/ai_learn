# Proposal

## Why

Knowledge-library previews currently show extracted document content as plain text and discard images returned by MinerU. Users need images embedded in PDF and DOCX files to appear in the original reading order. Markdown image handling adds a separate companion-file workflow; this change intentionally keeps Markdown as a single text document.

## What Changes

- Preserve images and their positions when MinerU processes PDF and DOCX files, and store the assets privately in OSS.
- Return ordered text/image preview blocks for PDF and DOCX while retaining the existing plain-text content field.
- Keep TXT and Markdown previews text-only. Markdown image syntax remains part of the document text and is not uploaded, resolved, or rendered as an image.
- Keep existing PDF, DOCX, TXT, and Markdown extraction, indexing, and question-generation behavior.
- Reuse the `ai-learn-question-images-hb` OSS bucket with an isolated object prefix, document ownership checks, short-lived signed reads, and document-scoped cleanup.

## Capabilities

### New Capabilities

<!-- None. This change extends the existing knowledge-library behavior. -->

### Modified Capabilities

- `knowledge-library`: preserve and display images extracted from PDF/DOCX; Markdown and TXT remain text-only.

## Impact

- Backend: MinerU ZIP parsing, private document-image storage, preview content API, and cleanup.
- Frontend: single-file document selection; render MinerU-extracted PDF/DOCX images in the content viewer; retain the existing mini-program visual style.
- Data and configuration: separate, cleanable document-image references in the existing OSS bucket; no change to question illustration keys or policies.
- Compatibility: the supported document formats and existing text extraction, RAG indexing, and question-generation paths remain unchanged.
