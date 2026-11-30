# Tasks

## 1. UI prototype review

- [x] 1.1 Review `prototype.html` with the user and capture approval or requested changes before implementation; keep Markdown single-file and text-only.

## 2. Image asset storage

- [x] 2.1 Add persistent document-image metadata and a migration; verify assets can be associated with a document and safely removed without changing existing document records.
- [x] 2.2 Reuse the `ai-learn-question-images-hb` bucket and current OSS credentials with the isolated `knowledge-document-images/` key prefix; verify signed reads and cleanup only accept document-owned keys and leave `question-illustrations/` objects untouched.
- [x] 2.3 Add image upload validation for supported raster types, file/count/aggregate bounds, and safe reference normalization; verify invalid images are rejected individually without blocking valid siblings.

## 3. Document parsing and preview API

- [x] 3.1 Extend MinerU ZIP parsing to retain only referenced PDF/DOCX image members and preserve text/image order; verify malformed paths and image failures cannot affect extracted text or RAG chunks.
- [x] 3.2 Preserve MinerU-extracted PDF/DOCX images during document processing; verify one document upload creates one processing job and image failures do not block text indexing.
- [x] 3.3 Return ordered text/image preview blocks while preserving the existing text field; verify document ownership checks apply to both content and image URLs.
- [x] 3.4 Add parser/API tests covering PDF/DOCX image blocks, text-only TXT/Markdown previews (including literal Markdown image syntax), missing images, cross-user access, and deletion cleanup retry.

## 4. Mini-program interaction

- [x] 4.1 Change the upload picker to select one supported document and upload it with progress; verify Markdown image files are not requested or uploaded.
- [x] 4.2 Render ordered text and images in the existing content sheet with readable placeholders and signed-URL refresh behavior; verify long content scrolls and the close control remains reachable.
- [x] 4.3 Verify PDF, DOCX, TXT, and Markdown previews in the mini-program, including a DOCX with an embedded image and Markdown containing image syntax; verify that the Markdown syntax remains plain text, with no companion upload or image placeholder.
