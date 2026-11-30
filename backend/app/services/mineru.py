"""MinerU document parsing through its asynchronous signed-upload API."""

from __future__ import annotations

import io
import mimetypes
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile, ZipInfo

import httpx

from app.config import Settings
from app.services.knowledge_documents import (
    MAX_DOCUMENT_IMAGE_BYTES,
    MAX_DOCUMENT_IMAGE_FILES,
    DocumentInputError,
    ImageInput,
    _markdown_sections,
    normalize_image_reference,
    validate_image_batch,
)

ProgressCallback = Callable[[int, int], None]
MAX_RESULT_ARCHIVE_BYTES = 100 * 1024 * 1024
POLL_INTERVAL_SECONDS = 3
_MARKDOWN_IMAGE = re.compile(
    r"!\[[^\]]*\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[^)]*)?\s*\)"
)


@dataclass(frozen=True)
class MinerUImage:
    source_reference: str
    filename: str
    media_type: str
    payload: bytes


@dataclass(frozen=True)
class MinerUExtraction:
    sections: list[tuple[str, str]]
    images: list[MinerUImage]


def extract_with_mineru(
    settings: Settings,
    filename: str,
    payload: bytes,
    *,
    document_id: str,
    max_chars: int,
    progress: ProgressCallback,
) -> MinerUExtraction:
    token = settings.mineru_api_token.get_secret_value().strip()
    if not token:
        raise DocumentInputError(
            "MINERU_NOT_CONFIGURED",
            "PDF 和 DOCX 资料解析服务未配置，请在后端设置 MINERU_API_TOKEN 后重试。",
        )
    if len(payload) > settings.document_max_upload_bytes:
        raise DocumentInputError("DOCUMENT_TOO_LARGE", "文件超过上传大小限制。")

    base_url = settings.mineru_api_base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {token}"}
    timeout = httpx.Timeout(connect=20, read=60, write=60, pool=20)
    deadline = time.monotonic() + settings.mineru_parse_timeout_seconds
    safe_data_id = "".join(character for character in document_id if character.isalnum() or character in "-_.")[:128]
    if not safe_data_id:
        safe_data_id = f"document-{int(time.time())}"

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        response = client.post(
            f"{base_url}/file-urls/batch",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "files": [
                    {
                        "name": PurePath(filename).name,
                        "data_id": safe_data_id,
                        "is_ocr": (
                            settings.mineru_pdf_is_ocr
                            if PurePath(filename).suffix.lower() == ".pdf"
                            else False
                        ),
                    }
                ],
                "model_version": settings.mineru_model_version,
                "language": "ch",
            },
        )
        response.raise_for_status()
        upload_data = _mineru_data(response.json(), "获取 MinerU 上传地址失败")
        batch_id = upload_data.get("batch_id")
        urls = upload_data.get("file_urls")
        if not isinstance(batch_id, str) or not isinstance(urls, list) or not urls:
            raise RuntimeError("MinerU 未返回可用的上传任务信息。")
        upload_url = urls[0]
        if not isinstance(upload_url, str):
            raise TypeError("MinerU 返回的上传地址无效。")

        upload_response = client.put(upload_url, content=payload, timeout=httpx.Timeout(120))
        upload_response.raise_for_status()

        result_url = f"{base_url}/extract-results/batch/{batch_id}"
        while time.monotonic() < deadline:
            result_response = client.get(result_url, headers=headers)
            result_response.raise_for_status()
            result_data = _mineru_data(result_response.json(), "查询 MinerU 解析状态失败")
            results = result_data.get("extract_result")
            if isinstance(results, list) and results:
                item = next(
                    (
                        entry
                        for entry in results
                        if isinstance(entry, dict) and entry.get("file_name") == PurePath(filename).name
                    ),
                    results[0],
                )
                if not isinstance(item, dict):
                    raise RuntimeError("MinerU 返回的解析结果格式无效。")
                state = item.get("state")
                extraction = item.get("extract_progress")
                if isinstance(extraction, dict):
                    done = _positive_int(extraction.get("extracted_pages"))
                    total = _positive_int(extraction.get("total_pages"))
                    progress(done, max(total, done, 1))
                else:
                    # Keep the worker lease alive while MinerU is queued or converting.
                    progress(0, 1)
                if state == "failed":
                    reason = str(item.get("err_msg") or "MinerU 无法解析该文件。")
                    raise DocumentInputError("MINERU_PARSE_FAILED", f"资料解析失败：{reason[:400]}")
                if state == "done":
                    archive_url = item.get("full_zip_url")
                    if not isinstance(archive_url, str) or not archive_url:
                        raise RuntimeError("MinerU 解析完成但没有返回结果文件。")
                    archive = bytearray()
                    with client.stream("GET", archive_url, timeout=httpx.Timeout(180)) as download:
                        download.raise_for_status()
                        for part in download.iter_bytes():
                            archive.extend(part)
                            if len(archive) > MAX_RESULT_ARCHIVE_BYTES:
                                raise DocumentInputError(
                                    "MINERU_RESULT_TOO_LARGE",
                                    "解析结果超过处理限制，请缩小文件后重试。",
                                )
                    return _markdown_from_archive(bytes(archive), max_chars)
            else:
                progress(0, 1)
            time.sleep(min(POLL_INTERVAL_SECONDS, max(0, deadline - time.monotonic())))

    raise TimeoutError("MinerU 解析超时，请稍后重试。")


def _mineru_data(payload: object, error_message: str) -> dict:
    if not isinstance(payload, dict) or payload.get("code") != 0:
        message = payload.get("msg") if isinstance(payload, dict) else None
        raise RuntimeError(f"{error_message}：{message or 'MinerU 返回异常'}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TypeError(f"{error_message}：MinerU 响应缺少 data 字段。")
    return data


def _positive_int(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _markdown_from_archive(archive: bytes, max_chars: int) -> MinerUExtraction:
    try:
        with ZipFile(io.BytesIO(archive)) as package:
            markdown_files = [
                entry
                for entry in package.infolist()
                if not entry.is_dir() and entry.filename.lower().endswith(".md")
            ]
            if not markdown_files:
                raise DocumentInputError("MINERU_RESULT_EMPTY", "MinerU 没有返回 Markdown 解析内容。")
            selected = next(
                (entry for entry in markdown_files if PurePath(entry.filename).name.lower() == "full.md"),
                markdown_files[0],
            )
            if selected.file_size > max_chars * 4:
                raise DocumentInputError("DOCUMENT_TEXT_TOO_LARGE", "文档提取文字超过处理限制。")
            raw = package.read(selected)
            archive_members: dict[str, ZipInfo | None] = {}
            markdown_directory = PurePath(selected.filename).parent.as_posix()
            for entry in package.infolist():
                if entry.is_dir():
                    continue
                normalized_member = normalize_image_reference(entry.filename)
                if normalized_member is None:
                    continue
                if normalized_member in archive_members:
                    archive_members[normalized_member] = None
                else:
                    archive_members[normalized_member] = entry
    except DocumentInputError:
        raise
    except (BadZipFile, OSError, KeyError) as error:
        raise DocumentInputError("MINERU_RESULT_INVALID", "MinerU 返回的解析文件无法读取。") from error

    try:
        markdown = raw.decode("utf-8-sig", errors="strict").strip()
    except UnicodeDecodeError as error:
        raise DocumentInputError("MINERU_RESULT_INVALID", "MinerU 返回的解析文件编码无效。") from error
    sections = _markdown_sections(markdown)
    if sum(len(location) + len(text) for location, text in sections) > max_chars:
        raise DocumentInputError("DOCUMENT_TEXT_TOO_LARGE", "文档提取文字超过处理限制。")
    references: list[str] = []
    for match in _MARKDOWN_IMAGE.finditer(markdown):
        normalized = normalize_image_reference(match.group(1) or match.group(2) or "")
        if normalized and normalized not in references:
            references.append(normalized)

    image_inputs: list[ImageInput] = []
    with ZipFile(io.BytesIO(archive)) as image_package:
        for reference in references[:MAX_DOCUMENT_IMAGE_FILES]:
            member_path = (
                f"{markdown_directory}/{reference}"
                if markdown_directory not in {"", "."}
                else reference
            )
            member = archive_members.get(member_path)
            if member is None:
                member = archive_members.get(reference)
            if member is None:
                continue
            if member.file_size > MAX_DOCUMENT_IMAGE_BYTES:
                continue
            try:
                payload = image_package.read(member)
            except (BadZipFile, OSError, KeyError):
                continue
            media_type = mimetypes.guess_type(PurePath(reference).name)[0] or "application/octet-stream"
            image_inputs.append(
                ImageInput(
                    filename=PurePath(reference).name,
                    media_type=media_type,
                    payload=payload,
                    source_reference=reference,
                )
            )
    validated_images, _rejected_images = validate_image_batch(image_inputs)
    images = [
        MinerUImage(
            source_reference=image.source_reference or image.filename,
            filename=image.filename,
            media_type=image.media_type,
            payload=image.payload,
        )
        for image in validated_images
    ]
    return MinerUExtraction(sections=sections, images=images)
