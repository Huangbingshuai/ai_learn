"""Grounded descriptions for images extracted from private knowledge documents."""

from __future__ import annotations

import base64
import re

import httpx
from openai import OpenAI, OpenAIError

from app.config import Settings

_ALLOWED_MEDIA_TYPES = {"image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"}
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
CAPTION_SYSTEM_PROMPT = """你负责把文档中的图片转成可检索的学习资料描述。只描述图片中可直接观察到的内容；不得根据常识补造图片未呈现的事实。图表需保留标题、坐标、图例、趋势、单位和关键数值；示意图需描述关键对象及其关系；普通图片概括与正文相关的主体和场景。结合提供的附近正文解释图片在文档中的含义，但明确区分可见内容与正文背景。使用资料的语言，简洁、客观、适合加入知识库检索。只返回一段纯文本，不要标题、列表、Markdown 或猜测。"""


class ImageCaptionError(RuntimeError):
    """A sanitized, per-image failure that is safe to record in logs."""


def caption_document_image(
    settings: Settings,
    *,
    payload: bytes,
    media_type: str,
    context: str,
    location: str,
) -> str:
    """Describe one already-extracted image through the configured OpenAI-compatible VLM."""
    if not settings.document_image_caption_ready:
        raise ImageCaptionError("图片描述模型未配置")
    if not payload or len(payload) > settings.document_image_caption_max_image_bytes:
        raise ImageCaptionError("图片为空或超出分析大小限制")
    normalized_media_type = media_type.split(";", 1)[0].strip().lower()
    if normalized_media_type not in _ALLOWED_MEDIA_TYPES:
        raise ImageCaptionError("图片格式不受支持")

    nearby_text = re.sub(r"\s+", " ", context).strip()
    nearby_text = _CONTROL_CHARACTERS.sub("", nearby_text)
    nearby_text = nearby_text[: settings.document_image_caption_max_context_chars]
    prompt = (
        f"资料位置：{location[:200] or '未知位置'}。\n"
        f"图片附近的原文：{nearby_text or '（无可用上下文）'}\n"
        "请生成这张图片的可检索描述。"
    )
    data_url = (
        f"data:{normalized_media_type};base64,"
        f"{base64.b64encode(payload).decode('ascii')}"
    )
    client: OpenAI | None = None
    try:
        client = OpenAI(
            api_key=settings.effective_document_image_caption_api_key,
            base_url=settings.effective_document_image_caption_base_url,
            timeout=settings.document_image_caption_timeout_seconds,
            max_retries=0,
        )
        response = client.chat.completions.create(
            model=settings.document_image_caption_model,
            messages=[
                {"role": "system", "content": CAPTION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
            temperature=0.1,
            max_tokens=800,
        )
        content = response.choices[0].message.content
    except (OpenAIError, httpx.HTTPError, IndexError, AttributeError, TypeError) as error:
        raise ImageCaptionError("图片描述服务调用失败") from error
    finally:
        if client is not None:
            client.close()

    if not isinstance(content, str):
        raise ImageCaptionError("图片描述服务返回了无效内容")
    caption = _CONTROL_CHARACTERS.sub("", content).strip()
    caption = re.sub(r"\s+", " ", caption)
    if not caption:
        raise ImageCaptionError("图片描述服务返回了空内容")
    if len(caption) > settings.document_image_caption_max_output_chars:
        caption = caption[: settings.document_image_caption_max_output_chars].rstrip()
    return caption
