"""Validation, extraction, and chunking for user supplied learning documents."""

from __future__ import annotations

import io
import posixpath
import re
from dataclasses import dataclass
from pathlib import PurePath
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from docx import Document
from pypdf import PdfReader
from pypdf.errors import PdfReadError

SUPPORTED_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}
SUPPORTED_IMAGE_TYPES = {
    ".png": ("image/png", (b"\x89PNG\r\n\x1a\n",)),
    ".jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".gif": ("image/gif", (b"GIF87a", b"GIF89a")),
    ".bmp": ("image/bmp", (b"BM",)),
    ".webp": ("image/webp", ()),
}
MAX_DOCUMENT_IMAGE_FILES = 20
MAX_DOCUMENT_IMAGE_BYTES = 10 * 1024 * 1024
MAX_DOCUMENT_IMAGE_TOTAL_BYTES = 30 * 1024 * 1024


class DocumentInputError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TextChunk:
    index: int
    content: str
    location: str


@dataclass(frozen=True)
class ImageInput:
    filename: str
    media_type: str
    payload: bytes
    source_reference: str | None = None


@dataclass(frozen=True)
class ValidatedImage:
    filename: str
    extension: str
    media_type: str
    payload: bytes
    source_reference: str | None = None


def normalize_image_reference(reference: str) -> str | None:
    """Normalize a local Markdown/archive image path and reject traversal/remote URLs."""
    if not isinstance(reference, str) or not reference.strip():
        return None
    raw = reference.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in raw):
        return None
    parsed = urlsplit(raw)
    if parsed.scheme or parsed.netloc:
        return None
    path = unquote(parsed.path).replace("\\", "/")
    if any(ord(character) < 32 or ord(character) == 127 for character in path):
        return None
    if not path or path.startswith("/") or re.match(r"^[a-zA-Z]:", path):
        return None
    parts = path.split("/")
    if any(part == ".." for part in parts):
        return None
    normalized = posixpath.normpath(path)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        return None
    return normalized


def validate_image_upload(image: ImageInput) -> ValidatedImage:
    if not image.payload:
        raise DocumentInputError("EMPTY_IMAGE", "图片文件为空。")
    if len(image.payload) > MAX_DOCUMENT_IMAGE_BYTES:
        raise DocumentInputError("IMAGE_TOO_LARGE", "单张图片不能超过 10 MB。")
    safe_filename = PurePath(image.filename.replace("\\", "/")).name.strip()
    if not safe_filename or safe_filename in {".", ".."}:
        raise DocumentInputError("INVALID_IMAGE_NAME", "图片文件名无效。")
    safe_filename = safe_filename[:255]
    extension = PurePath(safe_filename).suffix.lower()
    image_type = SUPPORTED_IMAGE_TYPES.get(extension)
    if image_type is None:
        raise DocumentInputError(
            "UNSUPPORTED_IMAGE", "图片仅支持 PNG、JPEG、GIF、BMP 和 WebP 格式。"
        )
    expected_media_type, signatures = image_type
    supplied = (image.media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    compatible_types = {expected_media_type, "application/octet-stream"}
    if extension in {".jpg", ".jpeg"}:
        compatible_types.add("image/pjpeg")
    if supplied not in compatible_types:
        raise DocumentInputError("IMAGE_TYPE_MISMATCH", "图片类型与文件扩展名不匹配。")
    if extension == ".webp":
        valid_signature = (
            len(image.payload) >= 12
            and image.payload[:4] == b"RIFF"
            and image.payload[8:12] == b"WEBP"
        )
    else:
        valid_signature = any(image.payload.startswith(signature) for signature in signatures)
    if not valid_signature:
        raise DocumentInputError("INVALID_IMAGE", "图片文件内容与格式不符或已损坏。")
    return ValidatedImage(
        filename=safe_filename,
        extension=extension.lstrip("."),
        media_type=expected_media_type,
        payload=image.payload,
        source_reference=image.source_reference,
    )


def validate_image_batch(
    images: list[ImageInput],
) -> tuple[list[ValidatedImage], list[tuple[str, DocumentInputError]]]:
    """Keep valid siblings and return a per-file error list for rejected image inputs."""
    accepted: list[ValidatedImage] = []
    rejected: list[tuple[str, DocumentInputError]] = []
    total_bytes = 0
    for index, image in enumerate(images):
        if index >= MAX_DOCUMENT_IMAGE_FILES:
            rejected.append(
                (image.filename, DocumentInputError("TOO_MANY_IMAGES", "一次最多添加 20 张图片。"))
            )
            continue
        try:
            validated = validate_image_upload(image)
        except DocumentInputError as error:
            rejected.append((image.filename, error))
            continue
        if total_bytes + len(validated.payload) > MAX_DOCUMENT_IMAGE_TOTAL_BYTES:
            rejected.append(
                (
                    image.filename,
                    DocumentInputError("IMAGE_BATCH_TOO_LARGE", "图片总大小不能超过 30 MB。"),
                )
            )
            continue
        accepted.append(validated)
        total_bytes += len(validated.payload)
    return accepted, rejected


def validate_upload(
    filename: str, media_type: str, payload: bytes, max_bytes: int
) -> tuple[str, str]:
    if not payload:
        raise DocumentInputError("EMPTY_DOCUMENT", "文件内容为空。")
    if len(payload) > max_bytes:
        raise DocumentInputError("DOCUMENT_TOO_LARGE", "文件超过上传大小限制。")
    safe_filename = PurePath(filename.replace("\\", "/")).name.strip()[:255]
    suffix = PurePath(safe_filename).suffix.lower()
    expected = SUPPORTED_TYPES.get(suffix)
    if expected is None:
        raise DocumentInputError("UNSUPPORTED_DOCUMENT", "仅支持 PDF、DOCX、TXT 和 Markdown 文件。")
    supplied = (media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    allowed = {expected}
    if suffix in {".md", ".markdown"}:
        allowed.add("text/plain")
    if supplied not in allowed and supplied != "application/octet-stream":
        raise DocumentInputError("DOCUMENT_TYPE_MISMATCH", "文件类型与扩展名不匹配。")
    if suffix == ".pdf" and not payload.startswith(b"%PDF-"):
        raise DocumentInputError("INVALID_DOCUMENT", "PDF 文件格式无效。")
    if suffix == ".docx":
        try:
            with ZipFile(io.BytesIO(payload)) as archive:
                if "word/document.xml" not in archive.namelist():
                    raise DocumentInputError("INVALID_DOCUMENT", "DOCX 文件格式无效。")
        except BadZipFile:
            raise DocumentInputError("INVALID_DOCUMENT", "DOCX 文件格式无效。") from None
    if suffix in {".txt", ".md", ".markdown"}:
        try:
            payload.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            raise DocumentInputError("INVALID_DOCUMENT", "文本文件必须使用 UTF-8 编码。") from None
        if b"\x00" in payload:
            raise DocumentInputError("INVALID_DOCUMENT", "文本文件包含无效字符。")
    return safe_filename, expected


def extract_sections(
    filename: str,
    payload: bytes,
    *,
    max_chars: int = 500_000,
    max_pdf_pages: int = 500,
) -> list[tuple[str, str]]:
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(payload), strict=True)
            if len(reader.pages) > max_pdf_pages:
                raise DocumentInputError(
                    "DOCUMENT_PAGE_LIMIT", f"PDF 页数超过限制（{max_pdf_pages} 页）。"
                )
            sections = [
                (f"第 {number} 页", (page.extract_text() or "").strip())
                for number, page in enumerate(reader.pages, 1)
            ]
            _enforce_extracted_limit(sections, max_chars)
            return sections
        except DocumentInputError:
            raise
        except Exception as error:
            raise DocumentInputError(
                "DOCUMENT_PARSE_FAILED", "PDF 无法解析，请确认文件未损坏。"
            ) from error
    if suffix == ".docx":
        try:
            with ZipFile(io.BytesIO(payload)) as archive:
                expanded_size = sum(item.file_size for item in archive.infolist())
            if expanded_size > max_chars * 8:
                raise DocumentInputError(
                    "DOCUMENT_EXPANDED_TOO_LARGE", "DOCX 解压后的内容超过处理限制。"
                )
            document = Document(io.BytesIO(payload))
            sections: list[tuple[str, str]] = []
            heading = "正文"
            body: list[str] = []
            for paragraph in document.paragraphs:
                text = paragraph.text.strip()
                if not text:
                    continue
                if paragraph.style and paragraph.style.name.startswith("Heading"):
                    if body:
                        sections.append((heading, "\n".join(body)))
                        body = []
                    heading = text[:120]
                else:
                    body.append(text)
            for table in document.tables:
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                    if cells:
                        body.append(" | ".join(cells))
            if body:
                sections.append((heading, "\n".join(body)))
            _enforce_extracted_limit(sections, max_chars)
            return sections
        except DocumentInputError:
            raise
        except Exception as error:
            raise DocumentInputError(
                "DOCUMENT_PARSE_FAILED", "DOCX 无法解析，请确认文件未损坏。"
            ) from error
    try:
        text = payload.decode("utf-8-sig", errors="strict").strip()
    except UnicodeDecodeError as error:
        raise DocumentInputError("DOCUMENT_PARSE_FAILED", "文本文件无法按 UTF-8 解析。") from error
    sections = _markdown_sections(text) if suffix in {".md", ".markdown"} else [("正文", text)]
    _enforce_extracted_limit(sections, max_chars)
    return sections


def validate_pdf_page_count(payload: bytes, max_pdf_pages: int) -> None:
    try:
        page_count = len(PdfReader(io.BytesIO(payload), strict=False).pages)
    except (PdfReadError, OSError, ValueError):
        # MinerU is more tolerant of some malformed PDF structures; let it parse
        # the file and apply its own page limit when the local reader cannot count.
        return
    if page_count > max_pdf_pages:
        raise DocumentInputError(
            "DOCUMENT_PAGE_LIMIT", f"PDF 页数超过当前解析限制（{max_pdf_pages} 页）。"
        )


def validate_docx_expanded_size(payload: bytes, max_chars: int) -> None:
    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            expanded_size = sum(item.file_size for item in archive.infolist())
    except BadZipFile as error:
        raise DocumentInputError("INVALID_DOCUMENT", "DOCX 文件格式无效。") from error
    if expanded_size > max_chars * 8:
        raise DocumentInputError(
            "DOCUMENT_EXPANDED_TOO_LARGE", "DOCX 解压后的内容超过处理限制。"
        )


def validate_extraction_quality(sections: list[tuple[str, str]]) -> None:
    """Reject extraction output dominated by a single repeated glyph sequence."""
    text = "".join(section for _, section in sections)
    visible = [character for character in text if not character.isspace()]
    if len(visible) < 150:
        return
    repeated = 0
    longest_run = 0
    run = 0
    previous = ""
    for character in visible:
        run = run + 1 if character == previous else 1
        if run >= 8:
            repeated += 1
        longest_run = max(longest_run, run)
        previous = character
    if longest_run >= 12 and repeated / len(visible) >= 0.12:
        raise DocumentInputError(
            "EXTRACTION_QUALITY_LOW",
            "文档文字识别结果异常，未能建立可靠索引。请重新导出文档后上传。",
        )


def _enforce_extracted_limit(sections: list[tuple[str, str]], max_chars: int) -> None:
    if sum(len(location) + len(text) for location, text in sections) > max_chars:
        raise DocumentInputError("DOCUMENT_TEXT_TOO_LARGE", "文档提取文字超过处理限制。")


def _markdown_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    heading = "正文"
    body: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            if body:
                sections.append((heading, "\n".join(body).strip()))
                body = []
            heading = match.group(1)[:120]
        else:
            body.append(line)
    if body:
        sections.append((heading, "\n".join(body).strip()))
    return sections


def chunk_sections(
    sections: list[tuple[str, str]], chunk_chars: int, overlap_chars: int
) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    for location, section in sections:
        text = re.sub(r"\s+", " ", section).strip()
        if not text:
            continue
        start = 0
        while start < len(text):
            end = min(start + chunk_chars, len(text))
            if end < len(text):
                boundary = max(
                    text.rfind("。", start, end),
                    text.rfind(".", start, end),
                    text.rfind(" ", start, end),
                )
                if boundary > start + chunk_chars // 2:
                    end = boundary + 1
            content = text[start:end].strip()
            if content:
                chunks.append(TextChunk(index=len(chunks), content=content, location=location))
            if end == len(text):
                break
            start = max(start + 1, end - overlap_chars)
    return chunks


def preview(sections: list[tuple[str, str]], max_chars: int = 500_000) -> str:
    return "\n\n".join(f"[{location}]\n{text}" for location, text in sections)[:max_chars]
