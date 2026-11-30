"""Deterministic classification and canonicalization for webpage quiz inputs."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.worker.ai import AIError
from app.worker.video_sources import (
    MAX_VIDEO_PROMPT_LENGTH,
    MAX_VIDEO_URL_LENGTH,
    VIDEO_URL,
    classify_video_text,
)

WEBPAGE_TRACKING_KEYS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "spm_id_from",
    "share_source",
    "share_medium",
    "timestamp",
    "utm_campaign",
    "utm_content",
    "utm_medium",
    "utm_source",
    "utm_term",
}
_TRAILING_PUNCTUATION = ".,，。;；!！?？)）]】}"


def classify_webpage_text(text: str) -> tuple[str, str] | None:
    """Return (canonical URL, optional learning question), or None without a URL.

    Call the video classifier first so known video hosts, including unsupported
    platforms, keep their existing source/error behavior.
    """
    # Reuse the authoritative video classifier here as well as at the API
    # boundary, so a future caller cannot accidentally fetch a video page.
    if classify_video_text(text) is not None:
        return None
    matches = list(VIDEO_URL.finditer(text))
    if not matches:
        if re.search(r"\b[A-Za-z][A-Za-z0-9+.-]*://", text):
            raise AIError("WEBPAGE_INVALID_LINK", "网页链接格式无效。", False)
        return None
    if len(matches) > 1:
        raise AIError("WEBPAGE_MULTIPLE_LINKS", "一次只能提交一个网页链接。", False)

    match = matches[0]
    raw = match.group(0).rstrip(_TRAILING_PUNCTUATION)
    if len(raw) > MAX_VIDEO_URL_LENGTH:
        raise AIError("WEBPAGE_INVALID_LINK", "网页链接过长，请提交单个有效链接。", False)
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as error:
        raise AIError("WEBPAGE_INVALID_LINK", "网页链接格式无效。", False) from error
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise AIError("WEBPAGE_INVALID_LINK", "请提交有效的 HTTP 或 HTTPS 网页链接。", False)
    if parsed.username or parsed.password:
        raise AIError("WEBPAGE_INVALID_LINK", "网页链接不能包含账号或密码。", False)
    if port not in (None, 80, 443):
        raise AIError("WEBPAGE_INVALID_LINK", "网页链接端口格式无效。", False)

    host = parsed.hostname.rstrip(".").lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise AIError("WEBPAGE_INVALID_LINK", "网页域名格式无效。", False) from error
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    if port is not None and not (
        parsed.scheme.lower() == "http" and port == 80
    ) and not (parsed.scheme.lower() == "https" and port == 443):
        netloc = f"{netloc}:{port}"

    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in WEBPAGE_TRACKING_KEYS
        ]
    )
    canonical = urlunsplit(
        (parsed.scheme.lower(), netloc, parsed.path or "/", query, "")
    )
    question = re.sub(r"\s+", " ", (text[: match.start()] + " " + text[match.end() :]).strip())
    question = re.sub(VIDEO_URL, "", question).strip(" ：:，,。；;\n\t")
    question = re.sub(r"[：:]\s+", " ", question).strip()
    if len(question) > MAX_VIDEO_PROMPT_LENGTH:
        raise AIError("INVALID_INPUT", "网页链接附带的学习问题请控制在 300 字以内。", False)
    return canonical, question
