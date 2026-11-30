# Design

## Context

See proposal.md for motivation and specs/knowledge-library/spec.md for observable behavior. The document worker already extracts MinerU sections and referenced images for PDF/DOCX, saves preview images to private OSS, then chunks and embeds the original sections. The stored preview text and RAG chunk text are currently produced from the same sections. Retrieval is hybrid vector and lexical search over `KnowledgeChunk.content`, so image meaning must be represented in that text before chunking and embedding to participate in both paths.

The reference project follows this pattern: provide an image to a multimodal model with nearby Markdown context, place the resulting description next to the image's text, then split and embed the enriched document. It does not depend on image-vector embeddings.

## Goals / Non-Goals

**Goals:**

- Make MinerU-extracted PDF/DOCX images discoverable through existing vector and lexical retrieval.
- Keep image descriptions grounded in both image content and nearby document text, with existing page/section locations.
- Preserve the original preview content and current private OSS image access model.
- Keep processing bounded, observable, resumable, and tolerant of individual image failures.
- Rebuild indexes for existing PDF/DOCX documents so the capability is available to previously uploaded material.

**Non-Goals:**

- Visual embedding search, image-to-image search, OCR replacement, or changing MinerU parsing.
- Processing image references in Markdown/TXT, downloading remote images, or adding user image uploads.
- Changing RAG routing, quiz generation, document preview rendering, or OSS bucket/prefix conventions.

## Decisions

### Generate contextual captions and index them as text

For each supported image returned by MinerU, send its bytes and a bounded excerpt of text surrounding the original image reference to a configurable multimodal caption model. Ask for a concise factual description of visible content, chart labels, relationships, and relevant text without inferring facts that are not visible. Keep the output in Chinese when the document context is Chinese and otherwise follow the document language.

Build a retrieval-only copy of extracted sections. At each image reference, insert a clearly labeled description and retain adjacent text; then run the existing chunker and embedding service on this enriched copy. This makes image information available to dense and lexical retrieval without schema changes to `KnowledgeChunk`. Do not expose OSS URLs, object keys, or raw binary data in chunk text. Keep the current extracted preview text untouched so the image and text preview remains faithful to the source.

Alternative considered: store descriptions in a separate image table and search it independently. That would add another retrieval path and require merging image hits with neighboring chunks and locations. Text enrichment fits the existing hybrid retrieval path and source attribution.

### Associate captions with source locations and nearby context

Use MinerU's normalized image reference to map each caption to its marker in the extracted sections. Include the section/page location in the generated prompt and preserve that location on the resulting chunks. If a marker cannot be associated safely, do not attach that caption elsewhere in the document; continue indexing the remaining text and mapped images.

Alternative considered: append all captions at the end of the document. This loses local context, weakens retrieval, and can produce misleading page attribution.

### Use a dedicated, configurable multimodal caption client

Add explicit settings for the caption endpoint/provider, model, credentials, timeout, per-document image limit, and bounded concurrency/request rate. Reuse the project's OpenAI-compatible request conventions where supported, but keep this model separate from the text embedding model and do not assume that the configured quiz-generation model accepts image inputs. Missing caption configuration disables only image analysis; document text is still indexed. Keep credentials server-side and redact them from logs.

Alternative considered: call the global quiz model directly. Providers and configured text models differ in vision support, which can make document processing fail unexpectedly or couple this background job to quiz-stage policy.

### Add a real image-analysis processing stage

After MinerU extraction and before chunking, set the job stage to `ANALYZING_IMAGES` for PDF/DOCX documents with image candidates. Report completed and total eligible images as actual units, refresh the worker lease during calls, and then transition to the existing chunking and embedding stages. For documents without image candidates, skip this stage. Update API progress weighting and the mini-program's stage label so this new stage is visible without treating estimated work as completed work.

Store successful captions alongside a resumable processing checkpoint keyed by document and normalized source reference, or recompute them when a job safely restarts. Caption generation must be idempotent so lease expiry or retry cannot duplicate descriptions in the enriched text. Remove stale caption state when document reprocessing replaces its MinerU extraction.

### Bound work and isolate image failures

Only analyze validated image payloads already extracted by MinerU; do not fetch URLs from Markdown or document content. Apply configured image-count, byte-size, timeout, concurrency, and request-rate limits. A timeout, invalid model response, corrupt image, or storage issue is recorded for that image and does not discard other captions or stop text indexing. An embedding/index failure remains a document-level failure under existing retry behavior.

Alternative considered: fail the entire document when any image cannot be captioned. This makes one malformed image block otherwise useful text and successful image descriptions from being used.

### Rebuild existing PDF/DOCX indexes in controlled batches

After deployment, enqueue existing READY PDF/DOCX documents through the same owner-scoped worker path for re-extraction and index replacement. Run in bounded batches with existing retries and idempotent chunk replacement; keep documents accessible according to current processing behavior and expose actual progress. Exclude Markdown/TXT and never change image object ownership or public accessibility. Provide a dry-run/count option and an operational rollback path to reprocess documents with the feature disabled, producing text-only chunks.

Alternative considered: apply the capability only to future uploads. That would leave existing documents silently behaving differently even though they already have MinerU images and were the motivating use case.

## Risks / Trade-offs

- Caption calls increase processing latency and model cost → Limit eligible images and concurrency per document, expose actual progress, and skip analysis when the caption service is unavailable.
- Captions can omit details or infer unsupported meaning → Use image-plus-nearby-context prompts, concise factual output, and image-level failure/quality checks; retrieval continues to cite the source document and page/section.
- Reprocessing may temporarily consume worker and embedding capacity → Use bounded batches, monitor queue depth, allow pausing/resuming, and preserve current retry limits.
- New processing stages may be unknown to older clients → Keep document status values unchanged, return stage as the existing string field, and provide a generic progress label fallback.
- Caption text can dominate a nearby chunk → Bound caption length and image count; preserve normal chunk-size and overlap limits.
- A caption provider may be missing or down → Keep text-only indexing functional and surface the stage outcome in operational logs/metrics without fabricating descriptions.

## Migration Plan

1. Add caption-model configuration and a multimodal client that can run disabled when credentials are absent.
2. Add image-to-context captioning and retrieval-only section enrichment; keep preview text and OSS assets unchanged.
3. Add `ANALYZING_IMAGES` progress reporting to the worker, API progress mapping, and mini-program stage label.
4. Verify new PDF/DOCX uploads: captions appear in chunks, vector and lexical retrieval can find them, and source locations remain correct. Verify Markdown/TXT behavior remains unchanged and per-image failures do not fail indexing.
5. Rebuild existing READY PDF/DOCX indexes in resumable bounded batches after caption configuration is available; monitor failed items and retry them.
6. Roll back by disabling caption generation and requeueing affected documents for existing text-only indexing. Keep previously stored preview images and their OSS namespace untouched.
