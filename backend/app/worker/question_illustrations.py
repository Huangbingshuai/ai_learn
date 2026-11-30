"""Optional question illustration selection, generation, and private persistence."""

from __future__ import annotations

import logging
import math
import re
import struct
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import timedelta

import httpx
import oss2

from app.config import Settings
from app.db import utcnow
from app.quota import QuotaReached, reserve_quota
from app.services.question_illustrations import illustration_bucket
from app.worker.ai import AIError
from app.worker.video_sources import fetch_public_bytes

logger = logging.getLogger(__name__)
_QUESTION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_IMAGE_PIXELS = 4_000_000
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _reserve_request(worker, settings: Settings) -> bool:
    now = utcnow()
    start = now.replace(second=0, microsecond=0)
    try:
        with worker.sessions.begin() as session:
            reserve_quota(
                session,
                f"question-illustration:{settings.question_illustration_model}",
                start,
                start + timedelta(minutes=1),
                settings.question_illustration_requests_per_minute,
            )
    except QuotaReached:
        return False
    return True


def _validate_png(data: bytes) -> tuple[int, int] | None:
    if len(data) < 57 or len(data) > _MAX_IMAGE_BYTES or not data.startswith(_PNG_SIGNATURE):
        return None
    offset = len(_PNG_SIGNATURE)
    width = height = bytes_per_pixel = 0
    idat = bytearray()
    saw_iend = False
    while offset + 12 <= len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        end = offset + 12 + length
        if end > len(data):
            return None
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        expected_crc = struct.unpack_from(">I", data, offset + 8 + length)[0]
        if zlib.crc32(kind + payload) & 0xFFFFFFFF != expected_crc:
            return None
        if offset == len(_PNG_SIGNATURE):
            if kind != b"IHDR" or length != 13:
                return None
            width, height = struct.unpack_from(">II", payload)
            bit_depth, color_type = payload[8], payload[9]
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
            if bit_depth not in {8, 16} or channels is None:
                return None
            bytes_per_pixel = channels * (bit_depth // 8)
            if not width or not height or width * height > _MAX_IMAGE_PIXELS:
                return None
        elif kind == b"IDAT":
            idat.extend(payload)
        elif kind == b"IEND":
            if length != 0:
                return None
            saw_iend = True
            offset = end
            break
        offset = end
    if not saw_iend or offset != len(data) or not idat:
        return None
    try:
        decoder = zlib.decompressobj()
        row_bytes = width * bytes_per_pixel
        expected_length = (row_bytes + 1) * height
        decoded = decoder.decompress(bytes(idat), min(_MAX_IMAGE_BYTES * 16, expected_length + 1))
        if not decoder.eof or len(decoded) != expected_length:
            return None
    except zlib.error:
        return None
    return width, height


def _image_url_for_prompt(settings: Settings, prompt: str) -> str:
    key = settings.dashscope_api_key.get_secret_value()
    if not key:
        raise ValueError("DashScope is not configured")
    endpoint = "https://dashscope.aliyuncs.com"
    url = f"{endpoint}/api/v1/services/aigc/image-generation/generation"
    headers = {
        "Authorization": f"Bearer {key}",
        "X-DashScope-Async": "enable",
        "Content-Type": "application/json",
    }
    timeout = httpx.Timeout(15, connect=5)
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response = client.post(
            url,
            headers=headers,
            json={
                "model": settings.question_illustration_model,
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": [{"text": prompt}],
                        }
                    ]
                },
                "parameters": {"size": "1024*1024", "n": 1},
            },
        )
        response.raise_for_status()
        body = response.json()
        task_id = body.get("output", {}).get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("Image provider did not return a task id")
        deadline = time.monotonic() + settings.question_illustration_timeout_seconds
        task_url = f"{endpoint}/api/v1/tasks/{task_id}"
        poll_delay = settings.question_illustration_poll_seconds
        while time.monotonic() < deadline:
            time.sleep(min(poll_delay, max(0, deadline - time.monotonic())))
            response = client.get(task_url, headers={"Authorization": f"Bearer {key}"})
            response.raise_for_status()
            body = response.json()
            output = body.get("output") or {}
            status = str(output.get("task_status") or body.get("task_status") or "").upper()
            if status == "SUCCEEDED":
                choices = output.get("choices") or []
                message = (
                    choices[0].get("message") if choices and isinstance(choices[0], dict) else None
                )
                content = message.get("content") if isinstance(message, dict) else None
                image_url = next(
                    (
                        item.get("image")
                        for item in content or []
                        if isinstance(item, dict) and isinstance(item.get("image"), str)
                    ),
                    None,
                )
                if isinstance(image_url, str) and image_url.startswith("https://"):
                    return image_url
                raise ValueError("Image provider returned no image URL")
            if status in {"FAILED", "CANCELED", "CANCELLED", "UNKNOWN"}:
                raise ValueError("Image generation task failed")
            poll_delay = min(poll_delay * 1.5, 8)
        raise TimeoutError("Image generation deadline reached")


def _generate_one(worker, settings: Settings, prompt: str, object_key: str) -> dict | None:
    if not _reserve_request(worker, settings):
        return None
    prompt = (
        "生成一张用于帮助理解题目知识点的简洁中文教育插图，风格清晰、准确、克制。"
        "只画概念关系或过程，不含文字、字母、数字、选项标记、答案提示、边框水印或装饰文字。"
        "内容只依据以下视觉描述，不增加事实或结论：" + prompt
    )
    # The generated image URL is provider-owned and short lived; copy it to private OSS immediately.
    try:
        provider_url = _image_url_for_prompt(settings, prompt)
        image_bytes = fetch_public_bytes(provider_url, limit=_MAX_IMAGE_BYTES, timeout=20)
    except AIError:
        raise
    except (httpx.HTTPError, TimeoutError, ValueError, OSError) as error:
        raise AIError(
            "QUESTION_ILLUSTRATION_UNAVAILABLE", "暂时无法生成题目配图。", True
        ) from error
    dimensions = _validate_png(image_bytes)
    if dimensions is None:
        return None
    bucket = illustration_bucket(settings)
    if bucket is None:
        return None
    try:
        bucket.put_object(
            object_key,
            image_bytes,
            headers={"x-oss-object-acl": "private", "Content-Type": "image/png"},
        )
    except oss2.exceptions.OssError as error:
        raise AIError("QUESTION_ILLUSTRATION_STORAGE", "配图保存失败。", True) from error
    width, height = dimensions
    return {"objectKey": object_key, "mimeType": "image/png", "width": width, "height": height}


def enrich_quiz(worker, claim, quiz: dict) -> dict:
    """Return the validated quiz with best-effort, optional OSS image references."""
    settings: Settings = worker.settings
    if not settings.question_illustration_ready:
        return quiz
    questions = quiz.get("questions")
    if not isinstance(questions, list) or not questions:
        return quiz
    max_images = max(1, math.floor(len(questions) * settings.question_illustration_max_ratio))
    try:
        selected = worker.ai.select_question_illustrations(quiz, max_images)
    except (AIError, ValueError, TypeError) as error:
        logger.info("Question illustration selection skipped error=%s", type(error).__name__)
        return quiz
    by_id = {
        item.get("questionId"): item
        for item in questions
        if isinstance(item, dict) and isinstance(item.get("questionId"), str)
    }
    choices = selected.get("choices", []) if isinstance(selected, dict) else []
    candidates: list[tuple[str, str]] = []
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        question_id, prompt = choice.get("questionId"), choice.get("visualBrief")
        if (
            isinstance(question_id, str)
            and question_id in by_id
            and _QUESTION_ID.fullmatch(question_id)
            and isinstance(prompt, str)
            and 20 <= len(prompt.strip()) <= 500
            and not by_id[question_id].get("illustration")
        ):
            candidates.append((question_id, prompt.strip()))
        if len(candidates) >= max_images:
            break
    if not candidates:
        return quiz
    pool = ThreadPoolExecutor(max_workers=settings.question_illustration_concurrency)
    futures: dict[Future, tuple[str, str]] = {}
    for question_id, prompt in candidates:
        object_key = f"question-illustrations/{claim.row_id}/{question_id}.png"
        futures[pool.submit(_generate_one, worker, settings, prompt, object_key)] = (
            question_id,
            prompt,
        )
    pending = set(futures)
    deadline = time.monotonic() + settings.question_illustration_timeout_seconds + 10
    while pending and time.monotonic() < deadline:
        done, pending = wait(pending, timeout=5, return_when=FIRST_COMPLETED)
        worker._extend_lease(claim, settings.question_illustration_timeout_seconds + 20)
        for future in done:
            question_id, _prompt = futures[future]
            try:
                illustration = future.result()
            except (
                AIError,
                httpx.HTTPError,
                oss2.exceptions.OssError,
                OSError,
                ValueError,
                TimeoutError,
            ) as error:
                logger.info(
                    "Question illustration omitted task=%s question=%s error=%s",
                    claim.row_id,
                    question_id,
                    type(error).__name__,
                )
                continue
            except Exception as error:  # noqa: BLE001 — provider SDK exceptions vary
                # A provider or storage SDK can raise an implementation-specific exception.
                # Keep failures isolated to this illustration and preserve the rest of the quiz.
                logger.info(
                    "Question illustration omitted task=%s question=%s error=%s",
                    claim.row_id,
                    question_id,
                    type(error).__name__,
                )
                continue
            if illustration:
                by_id[question_id]["illustration"] = illustration
    for future in pending:
        future.cancel()
    pool.shutdown(wait=True, cancel_futures=True)
    return quiz
