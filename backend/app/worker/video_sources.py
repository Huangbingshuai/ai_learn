"""Public video URL classification and bounded subtitle/audio extraction."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import tempfile
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.worker.ai import AIError

VIDEO_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+", re.IGNORECASE)
SUPPORTED_HOSTS = {
    "bilibili.com": "BILIBILI",
    "www.bilibili.com": "BILIBILI",
    "m.bilibili.com": "BILIBILI",
    "b23.tv": "BILIBILI",
    "douyin.com": "DOUYIN",
    "www.douyin.com": "DOUYIN",
    "v.douyin.com": "DOUYIN",
    "xiaohongshu.com": "XIAOHONGSHU",
    "www.xiaohongshu.com": "XIAOHONGSHU",
    "xhslink.com": "XIAOHONGSHU",
    "www.xhslink.com": "XIAOHONGSHU",
    "kuaishou.com": "KUAISHOU",
    "www.kuaishou.com": "KUAISHOU",
    "m.kuaishou.com": "KUAISHOU",
    "v.kuaishou.com": "KUAISHOU",
}
DOUYIN_HOSTS = {
    *(host for host, platform in SUPPORTED_HOSTS.items() if platform == "DOUYIN"),
    "www.iesdouyin.com",
}
RECOGNIZED_VIDEO_HOSTS = {
    *SUPPORTED_HOSTS,
    "ixigua.com",
    "www.ixigua.com",
    "xigua.com",
    "www.xigua.com",
    "iqiyi.com",
    "www.iqiyi.com",
    "v.qq.com",
    "video.qq.com",
    "youku.com",
    "v.youku.com",
    "weibo.com",
    "www.weibo.com",
    "video.weibo.com",
    "weibo.cn",
    "m.weibo.cn",
    "xiaohongshu.com",
    "www.xiaohongshu.com",
    "xhslink.com",
    "www.xhslink.com",
    "youtube.com",
    "www.youtube.com",
}
TRACKING_KEYS = {"spm_id_from", "from_source", "share_source", "share_medium", "timestamp"}
MAX_VIDEO_URL_LENGTH = 2048
MAX_VIDEO_PROMPT_LENGTH = 300
# Allow a maximum-length URL, the user's prompt, and platform share-card text
# that is discarded while classifying the video input.
MAX_VIDEO_INPUT_LENGTH = MAX_VIDEO_URL_LENGTH + MAX_VIDEO_PROMPT_LENGTH + 120
MAX_AUDIO_BYTES = 100 * 1024 * 1024
MAX_VIDEO_BYTES = 512 * 1024 * 1024
MAX_VIDEO_SECONDS = 120 * 60
DOUYIN_VIDEO_ID = re.compile(r"(?:/video/|/share/video/)(\d+)")


def _host_matches(host: str, domains: set[str]) -> bool:
    return host.lower().rstrip(".") in domains


def classify_video_text(text: str) -> tuple[str, str, str] | None:
    """Return (route, URL) for one supported/recognized video URL, or None."""
    matches = list(VIDEO_URL.finditer(text))
    if not matches:
        return None
    if len(matches) > 1:
        # Ordinary web pages are classified by the webpage route. Only claim
        # ambiguous input here when at least one URL is a known video host.
        hosts = []
        for match in matches:
            try:
                host = urlsplit(match.group(0).rstrip(".,，。;；!！?？)）]】")).hostname
            except ValueError:
                host = None
            hosts.append((host or "").lower().rstrip("."))
        video_hosts = [host for host in hosts if _host_matches(host, RECOGNIZED_VIDEO_HOSTS)]
        if not video_hosts:
            return None
        if any(host not in SUPPORTED_HOSTS for host in video_hosts):
            raise AIError(
                "VIDEO_PLATFORM_UNSUPPORTED",
                "目前暂不支持该视频平台，现支持哔哩哔哩、抖音、快手和小红书。",
                False,
            )
        raise AIError("VIDEO_INVALID_LINK", "一次只能提交一个视频链接。", False)
    raw = matches[0].group(0).rstrip(".,，。;；!！?？)）]】")
    if len(raw) > MAX_VIDEO_URL_LENGTH:
        raise AIError("VIDEO_INVALID_LINK", "视频链接过长，请提交平台分享链接。", False)
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise AIError("VIDEO_INVALID_LINK", "视频链接格式无效。", False) from None
    if not parsed.hostname:
        return None
    host = parsed.hostname.lower().rstrip(".")
    supported = next(
        (platform for domain, platform in SUPPORTED_HOSTS.items() if _host_matches(host, {domain})),
        None,
    )
    recognized_video = _host_matches(host, RECOGNIZED_VIDEO_HOSTS)
    if not supported and not recognized_video:
        return None
    if parsed.scheme not in {"http", "https"}:
        raise AIError("VIDEO_INVALID_LINK", "请提交有效的公开视频链接。", False)
    try:
        port = parsed.port
    except ValueError as error:
        raise AIError("VIDEO_INVALID_LINK", "视频链接端口格式无效。", False) from error
    if parsed.username or parsed.password or port not in (None, 80, 443):
        raise AIError("VIDEO_INVALID_LINK", "视频链接格式无效。", False)
    if not supported and _host_matches(host, RECOGNIZED_VIDEO_HOSTS):
        raise AIError(
            "VIDEO_PLATFORM_UNSUPPORTED",
            "目前暂不支持该视频平台，现支持哔哩哔哩、抖音、快手和小红书。",
            False,
        )
    if not supported:
        return None
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_KEYS
    ]
    canonical = urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", urlencode(query), "")
    )
    before_url = text[: matches[0].start()]
    after_url = text[matches[0].end() :]
    # Copied Douyin share cards prepend a short timestamp/device token before
    # the video's long caption. The video itself supplies the learning source,
    # so don't mistake that share-card caption for a user-authored prompt.
    if supported == "DOUYIN" and re.match(
        r"^\s*\d{1,2}(?:\.\d+)?\s+(?:\S+\s+){1,4}\S+:/", before_url
    ):
        before_url = ""
    if supported == "XIAOHONGSHU":
        before_url = re.sub(
            r"^\s*\d+\s+【[^】]*\|\s*小红书\s*-\s*你的生活兴趣社区】"
            r"\s+😆\s+\S+\s+😆\s*",
            "",
            before_url,
        )
        before_url = re.sub(
            r"^\s*\d{1,2}(?:\.\d+)?\s+复制打开小红书[，,]?\s*看看【.*?】(?:的笔记)?\s*",
            "",
            before_url,
        )
    question = re.sub(r"\s+", " ", (before_url + " " + after_url).strip())
    question = re.sub(r"[A-Za-z][A-Za-z0-9+.-]*://\S+", "", question).strip(" ：:，,。；;\n\t")
    # Douyin share cards append a fixed instruction after the URL. Treat that
    # platform boilerplate as part of the link, not as the user's study prompt.
    question = re.sub(
        r"(?:复制此链接[，,]\s*打开.{0,12}?搜索[，,]\s*直接观看视频[！!。]?\s*)+$",
        "",
        question,
    ).strip(" ：:，,。；;\n\t")
    question = re.sub(
        r"(?:复制打开小红书[，,]?\s*看看【.*?】(?:的笔记)?[！!。]?\s*)+$",
        "",
        question,
    ).strip(" ：:，,。；;\n\t")
    if len(question) > MAX_VIDEO_PROMPT_LENGTH:
        raise AIError("INVALID_INPUT", "视频链接后的学习问题请控制在 300 字以内。", False)
    return supported, canonical, question


def _resolve_public(host: str) -> None:
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError as error:
        raise AIError("VIDEO_UNAVAILABLE", "暂时无法连接视频平台，请稍后重试。", True) from error
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)


def _resolve_douyin_host(host: str) -> None:
    """Allow Clash fake-IP DNS only for the exact supported Douyin hosts."""
    if host.lower().rstrip(".") not in DOUYIN_HOSTS:
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)
    try:
        addresses = {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except OSError as error:
        raise AIError("VIDEO_UNAVAILABLE", "暂时无法连接视频平台，请稍后重试。", True) from error
    fake_ip_range = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not address.is_global and address not in fake_ip_range for address in addresses
    ):
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)


def _resolve_xiaohongshu_host(host: str) -> None:
    """Allow Clash fake-IP DNS only for exact supported Xiaohongshu hosts."""
    xiaohongshu_hosts = {
        "xiaohongshu.com",
        "www.xiaohongshu.com",
        "xhslink.com",
        "www.xhslink.com",
    }
    if host.lower().rstrip(".") not in xiaohongshu_hosts:
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)
    try:
        addresses = {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except OSError as error:
        raise AIError("VIDEO_UNAVAILABLE", "暂时无法连接视频平台，请稍后重试。", True) from error
    fake_ip_range = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not address.is_global and address not in fake_ip_range for address in addresses
    ):
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)


def _resolve_kuaishou_host(host: str) -> None:
    """Allow Clash fake-IP DNS only for exact supported Kuaishou hosts."""
    kuaishou_hosts = {key for key, platform in SUPPORTED_HOSTS.items() if platform == "KUAISHOU"}
    if host.lower().rstrip(".") not in kuaishou_hosts:
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)
    try:
        addresses = {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except OSError as error:
        raise AIError("VIDEO_UNAVAILABLE", "暂时无法连接视频平台，请稍后重试。", True) from error
    fake_ip_range = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not address.is_global and address not in fake_ip_range for address in addresses
    ):
        raise AIError("VIDEO_INVALID_LINK", "视频链接指向非公开网络地址。", False)


def _resolve_dashscope_result_host(host: str) -> None:
    """Allow Clash fake-IP DNS only for DashScope's result bucket hostname."""
    normalized_host = host.lower().rstrip(".")
    allowed_patterns = (
        r"dashscope-result(?:-[a-z0-9-]+)?\.oss-[a-z0-9-]+\.aliyuncs\.com",
        r"dashscope-[a-z0-9-]+\.oss-accelerate\.aliyuncs\.com",
    )
    if not any(re.fullmatch(pattern, normalized_host) for pattern in allowed_patterns):
        raise AIError("VIDEO_INVALID_LINK", "语音识别结果地址无效。", False)
    try:
        addresses = {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
    except OSError as error:
        raise AIError("VIDEO_UNAVAILABLE", "暂时无法连接语音识别结果服务。", True) from error
    fake_ip_range = ipaddress.ip_network("198.18.0.0/15")
    if not addresses or any(
        not address.is_global and address not in fake_ip_range for address in addresses
    ):
        raise AIError("VIDEO_INVALID_LINK", "语音识别结果地址无效。", False)


def resolve_video_redirects(url: str) -> str:
    """Follow only bounded public redirects before handing the canonical URL to yt-dlp."""
    allowed_redirect_hosts = {*SUPPORTED_HOSTS, *DOUYIN_HOSTS}
    current = url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    with httpx.Client(
        timeout=8, follow_redirects=False, trust_env=False, headers=headers
    ) as client:
        for _ in range(6):
            parsed = urlsplit(current)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.hostname.lower() not in allowed_redirect_hosts
            ):
                raise AIError("VIDEO_INVALID_LINK", "视频分享链接跳转到了不受支持的地址。", False)
            if parsed.hostname.lower() in DOUYIN_HOSTS:
                _resolve_douyin_host(parsed.hostname)
            elif SUPPORTED_HOSTS.get(parsed.hostname.lower()) == "XIAOHONGSHU":
                _resolve_xiaohongshu_host(parsed.hostname)
            elif SUPPORTED_HOSTS.get(parsed.hostname.lower()) == "KUAISHOU":
                _resolve_kuaishou_host(parsed.hostname)
            else:
                _resolve_public(parsed.hostname)
            try:
                with client.stream(
                    "GET",
                    current,
                    headers={
                        "Range": "bytes=0-0",
                        "Referer": f"{parsed.scheme}://{parsed.hostname}/",
                    },
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                    else:
                        location = None
                        if response.status_code >= 400:
                            raise AIError("VIDEO_UNAVAILABLE", "该视频当前无法公开读取。", False)
                    response_url = response.url
            except httpx.HTTPError as error:
                raise AIError("VIDEO_UNAVAILABLE", "暂时无法读取该公开视频。", True) from error
            if not location:
                return current
            current = str(response_url.join(location))
            if parsed.scheme == "https" and urlsplit(current).scheme != "https":
                raise AIError("VIDEO_INVALID_LINK", "视频分享链接不能跳转到不安全地址。", False)
    raise AIError("VIDEO_INVALID_LINK", "视频分享链接跳转次数过多。", False)


def fetch_public_bytes(
    url: str,
    *,
    limit: int,
    timeout: float = 15,
    headers: dict[str, str] | None = None,
) -> bytes:
    current = url
    with httpx.Client(
        timeout=timeout, follow_redirects=False, trust_env=False, headers=headers
    ) as client:
        for _ in range(6):
            parsed = urlsplit(current)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise AIError("VIDEO_INVALID_LINK", "视频媒体链接无效。", False)
            if parsed.hostname.lower().startswith("dashscope-") and ".oss-" in parsed.hostname:
                _resolve_dashscope_result_host(parsed.hostname)
            else:
                _resolve_public(parsed.hostname)
            try:
                with client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            break
                        current = str(response.url.join(location))
                        continue
                    response.raise_for_status()
                    length = response.headers.get("content-length")
                    if length and int(length) > limit:
                        raise AIError("VIDEO_MEDIA_TOO_LARGE", "媒体文件超出处理上限。", False)
                    data = bytearray()
                    for chunk in response.iter_bytes(64 * 1024):
                        data.extend(chunk)
                        if len(data) > limit:
                            raise AIError("VIDEO_MEDIA_TOO_LARGE", "媒体文件超出处理上限。", False)
                    return bytes(data)
            except AIError:
                raise
            except Exception as error:
                raise AIError("VIDEO_UNAVAILABLE", "暂时无法读取视频字幕。", True) from error
    raise AIError("VIDEO_INVALID_LINK", "视频字幕链接跳转次数过多。", False)


def download_public_file(
    url: str,
    destination: Path,
    *,
    limit: int,
    timeout: float = 60,
    headers: dict[str, str] | None = None,
) -> int:
    """Stream a public media URL to a temporary file under a strict byte limit."""
    current = url
    with httpx.Client(
        timeout=timeout, follow_redirects=False, trust_env=False, headers=headers
    ) as client:
        for _ in range(6):
            parsed = urlsplit(current)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise AIError("VIDEO_INVALID_LINK", "视频媒体链接无效。", False)
            _resolve_public(parsed.hostname)
            try:
                with client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            break
                        current = str(response.url.join(location))
                        continue
                    response.raise_for_status()
                    length = response.headers.get("content-length")
                    if length and int(length) > limit:
                        raise AIError("VIDEO_MEDIA_TOO_LARGE", "视频文件超出处理上限。", False)
                    size = 0
                    with destination.open("wb") as output:
                        for chunk in response.iter_bytes(256 * 1024):
                            size += len(chunk)
                            if size > limit:
                                raise AIError(
                                    "VIDEO_MEDIA_TOO_LARGE", "视频文件超出处理上限。", False
                                )
                            output.write(chunk)
                    if size == 0:
                        raise AIError("VIDEO_UNAVAILABLE", "抖音视频媒体内容为空。", False)
                    return size
            except AIError:
                raise
            except httpx.HTTPError as error:
                raise AIError("VIDEO_UNAVAILABLE", "暂时无法读取公开视频媒体。", True) from error
    raise AIError("VIDEO_INVALID_LINK", "视频媒体链接跳转次数过多。", False)


def parse_caption(raw: str, extension: str) -> list[dict]:
    """Parse WebVTT, SRT or yt-dlp JSON3 captions into timestamped segments."""
    extension = extension.lower().lstrip(".")
    rows: list[dict] = []
    if extension in {"json3", "json"}:
        try:
            events = json.loads(raw).get("events", [])
        except (ValueError, AttributeError):
            return []
        for item in events:
            text = "".join(part.get("utf8", "") for part in item.get("segs", []))
            start = max(0, int(item.get("tStartMs", 0))) / 1000
            end = start + max(0, int(item.get("dDurationMs", 0))) / 1000
            _append_segment(rows, text, start, end)
        return rows
    pattern = re.compile(
        r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*"
        r"(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})[^\n]*\n(?P<text>.*?)(?=\n\s*\n|\Z)",
        re.DOTALL,
    )
    for match in pattern.finditer(raw):

        def seconds(value: str) -> float:
            parts = value.replace(",", ".").split(":")
            if len(parts) == 2:
                minutes, second = parts
                return int(minutes) * 60 + float(second)
            hours, minutes, second = parts
            return int(hours) * 3600 + int(minutes) * 60 + float(second)

        text = re.sub(r"<[^>]+>", "", match.group("text")).replace("&amp;", "&").strip()
        _append_segment(rows, text, seconds(match.group("start")), seconds(match.group("end")))
    return rows


def _append_segment(rows: list[dict], text: str, start: float, end: float) -> None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()
    if not text or end < start or text in {row["text"] for row in rows[-20:]}:
        return
    rows.append({"start": round(start, 3), "end": round(end, 3), "text": text[:1600]})


def _douyin_aweme_id(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname not in DOUYIN_HOSTS:
        raise AIError("VIDEO_INVALID_LINK", "抖音视频链接无效。", False)
    match = DOUYIN_VIDEO_ID.search(parsed.path)
    if not match:
        query = dict(parse_qsl(parsed.query))
        candidate = query.get("modal_id") or query.get("aweme_id")
        if candidate and candidate.isdigit():
            return candidate
        raise AIError("VIDEO_UNAVAILABLE", "无法从抖音分享链接中识别视频。", False)
    return match.group(1)


def _find_aweme_detail(value: object) -> dict | None:
    if isinstance(value, dict):
        detail = value.get("aweme_detail")
        if isinstance(detail, dict) and isinstance(detail.get("video"), dict):
            return detail
        if (value.get("aweme_id") or value.get("awemeId")) and isinstance(value.get("video"), dict):
            return value
        for child in value.values():
            found = _find_aweme_detail(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_aweme_detail(child)
            if found:
                return found
    return None


def _douyin_play_url(detail: dict) -> str | None:
    video = detail.get("video") or {}
    for key in (
        "play_addr_265",
        "play_addr",
        "playAddr",
        "download_addr",
        "downloadAddr",
    ):
        address = video.get(key)
        if isinstance(address, dict):
            urls = address.get("url_list") or address.get("urlList") or []
            for candidate in urls:
                if isinstance(candidate, str) and candidate.startswith("https://"):
                    return candidate
        elif isinstance(address, str) and address.startswith("https://"):
            return address
    return None


def _remove_douyin_watermark(url: str) -> str:
    """Normalize Douyin playwm URLs while preserving signed query parameters."""
    parsed = urlsplit(url)
    path = re.sub(r"/playwm?/", "/play/", parsed.path)
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _douyin_metadata(detail: dict) -> dict:
    play_url = _douyin_play_url(detail)
    if not play_url:
        raise AIError("VIDEO_UNAVAILABLE", "抖音公开视频没有返回可读取的媒体地址。", False)
    parsed = urlsplit(play_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise AIError("VIDEO_INVALID_LINK", "抖音返回的媒体地址无效。", False)
    video = detail.get("video") or {}
    duration_ms = float(video.get("duration") or 0)
    if duration_ms <= 0:
        raise AIError("VIDEO_UNAVAILABLE", "抖音没有提供有效的视频时长。", False)
    duration = duration_ms / 1000
    if duration > MAX_VIDEO_SECONDS:
        raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)
    title = re.sub(r"\s+", " ", str(detail.get("desc") or "抖音视频")).strip()[:200]
    return {
        "title": title or "抖音视频",
        "duration": duration,
        "subtitles": {},
        "automatic_captions": {},
        "_douyin_video_url": _remove_douyin_watermark(play_url),
    }


def _parse_douyin_iteminfo(response: bytes) -> dict | None:
    """Parse the public iteminfo API response; unsupported/encrypted responses fall back."""
    try:
        payload = json.loads(response)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("status_code") not in (None, 0):
        return None
    detail = _find_aweme_detail(payload.get("item_list") or payload)
    if not detail:
        return None
    return _douyin_metadata(detail)


def _fetch_douyin_bytes(url: str, *, headers: dict[str, str], limit: int) -> bytes:
    """Fetch bounded metadata only from Douyin-owned HTTPS hosts."""
    current = url
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        for _ in range(6):
            parsed = urlsplit(current)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.hostname.lower() not in DOUYIN_HOSTS
                or parsed.username
                or parsed.password
            ):
                raise AIError("VIDEO_INVALID_LINK", "抖音解析接口跳转到了不受支持的地址。", False)
            _resolve_douyin_host(parsed.hostname)
            try:
                with client.stream("GET", current, headers=headers) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            break
                        current = str(response.url.join(location))
                        continue
                    if response.status_code >= 400:
                        raise AIError("VIDEO_UNAVAILABLE", "抖音公开视频当前无法读取。", True)
                    length = response.headers.get("content-length")
                    if length and int(length) > limit:
                        raise AIError("VIDEO_MEDIA_TOO_LARGE", "抖音视频信息页面超出处理上限。", False)
                    data = bytearray()
                    for chunk in response.iter_bytes(64 * 1024):
                        data.extend(chunk)
                        if len(data) > limit:
                            raise AIError(
                                "VIDEO_MEDIA_TOO_LARGE", "抖音视频信息页面超出处理上限。", False
                            )
                    return bytes(data)
            except AIError:
                raise
            except httpx.HTTPError as error:
                raise AIError("VIDEO_UNAVAILABLE", "暂时无法读取抖音公开视频。", True) from error
    raise AIError("VIDEO_INVALID_LINK", "抖音解析接口跳转次数过多。", False)


def _parse_douyin_router_data(page: bytes) -> dict:
    html = unescape(page.decode("utf-8", errors="replace"))
    marker = re.search(r"(?:window\.)?_ROUTER_DATA\s*=\s*", html)
    if not marker:
        raise AIError("VIDEO_UNAVAILABLE", "抖音公开视频没有返回可解析的视频信息。", False)
    decoder = json.JSONDecoder()
    try:
        payload, _ = decoder.raw_decode(html[marker.end() :].lstrip())
    except (ValueError, TypeError) as error:
        raise AIError("VIDEO_UNAVAILABLE", "抖音公开视频信息暂时无法解析。", False) from error
    detail = _find_aweme_detail(payload)
    if not detail:
        raise AIError("VIDEO_UNAVAILABLE", "抖音公开视频没有返回可读取的视频内容。", False)
    return _douyin_metadata(detail)


def _extract_douyin_audio(
    metadata: dict, *, max_duration_seconds: int, max_audio_bytes: int
) -> bytes:
    try:
        import imageio_ffmpeg
    except ImportError as error:
        raise AIError("VIDEO_EXTRACTOR_UNAVAILABLE", "视频音轨提取组件暂不可用。", False) from error
    video_url = metadata.get("_douyin_video_url")
    if not isinstance(video_url, str):
        raise AIError("VIDEO_AUDIO_UNAVAILABLE", "抖音视频没有可读取的音轨地址。", False)
    referer = "https://www.douyin.com/"
    with tempfile.TemporaryDirectory(prefix="qingzhi-douyin-") as directory:
        source = Path(directory) / "source.mp4"
        target = Path(directory) / "audio.m4a"
        download_public_file(
            video_url,
            source,
            limit=MAX_VIDEO_BYTES,
            timeout=60,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                    "Version/16.0 Mobile/15E148 Safari/604.1"
                ),
                "Referer": referer,
            },
        )
        try:
            completed = subprocess.run(
                [
                    imageio_ffmpeg.get_ffmpeg_exe(),
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(source),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-b:a",
                    "32k",
                    "-t",
                    str(min(max_duration_seconds, int(metadata["duration"]) + 1)),
                    "-y",
                    str(target),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise AIError("VIDEO_AUDIO_UNAVAILABLE", "暂时无法提取抖音视频音轨。", False) from error
        if completed.returncode or not target.is_file():
            raise AIError("VIDEO_AUDIO_UNAVAILABLE", "抖音视频音轨解码失败。", False)
        if target.stat().st_size > max_audio_bytes:
            raise AIError("VIDEO_AUDIO_TOO_LARGE", "视频音轨超过暂存大小上限。", False)
        return target.read_bytes()


def _extract_douyin_public_video(
    url: str,
    *,
    audio: bool,
    max_duration_seconds: int,
    max_audio_bytes: int,
) -> dict:
    aweme_id = _douyin_aweme_id(url)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://www.douyin.com/",
    }
    iteminfo_url = (
        "https://www.iesdouyin.com/web/api/v2/aweme/iteminfo/"
        f"?{urlencode({'item_ids': aweme_id})}"
    )
    metadata = None
    try:
        response = _fetch_douyin_bytes(iteminfo_url, headers=headers, limit=8 * 1024 * 1024)
        metadata = _parse_douyin_iteminfo(response)
    except AIError as error:
        if error.code != "VIDEO_UNAVAILABLE":
            raise

    if metadata is None:
        share_page_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
        page = _fetch_douyin_bytes(share_page_url, headers=headers, limit=8 * 1024 * 1024)
        metadata = _parse_douyin_router_data(page)
    if metadata["duration"] > max_duration_seconds:
        raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)
    if audio:
        metadata["_audio_bytes"] = _extract_douyin_audio(
            metadata, max_duration_seconds=max_duration_seconds, max_audio_bytes=max_audio_bytes
        )
    return metadata


def _alapi_request(path: str, token: str, body: dict, *, polling: bool) -> dict:
    """Call a documented ALAPI video endpoint with its JSON token contract."""
    endpoint = f"https://v3.alapi.cn/api/{path}"
    request_body = {"token": token, **body}
    try:
        with httpx.Client(
            timeout=30,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept": "application/json"},
        ) as client:
            response = client.post(endpoint, json=request_body)
    except httpx.HTTPError as error:
        # A submission timeout can happen after the provider accepted and billed the task.
        # Do not automatically submit it again without a task ID.
        raise AIError(
            "VIDEO_PARSER_UNAVAILABLE",
            "ALAPI 请求未能确认结果；为避免重复提交计费，请稍后手动重试。",
            polling,
        ) from error

    if response.status_code in {401, 403}:
        raise AIError("VIDEO_PARSER_CONFIGURATION", "ALAPI Token 无效或未开通短视频接口。", False)
    if response.status_code == 429:
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 请求频率已达上限，请稍后重试。", polling)
    if response.status_code >= 500:
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 服务暂时不可用。", polling)
    if response.status_code >= 400:
        raise AIError("VIDEO_UNAVAILABLE", "ALAPI 无法读取该视频链接。", False)

    try:
        payload = response.json()
    except (ValueError, TypeError) as error:
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 返回了无效数据。", polling) from error
    if not isinstance(payload, dict):
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 返回了无效数据。", polling)
    code = payload.get("code")
    if isinstance(code, str) and code.isdecimal():
        code = int(code)
    if code != 200 or payload.get("success") is False:
        if code in {10001, 10002, 10003, 10004, 10005, 10008, 10009, 10010}:
            raise AIError(
                "VIDEO_PARSER_CONFIGURATION",
                "ALAPI Token 无效、接口未申请或可用额度不足。",
                False,
            )
        if code == 400 and path == "videoasr/submit":
            raise AIError(
                "VIDEO_UNAVAILABLE",
                "ALAPI 无法解析该视频分享链接，请确认链接有效且内容可公开访问。",
                False,
            )
        retryable = polling and code == 10011
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 未能受理该视频提取请求。", retryable)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AIError("VIDEO_PARSER_UNAVAILABLE", "ALAPI 没有返回视频提取任务数据。", polling)
    return data


def submit_alapi_video_transcript(url: str, token: str) -> dict:
    """Submit one public share URL; ALAPI bills submissions, not free polling."""
    return _alapi_request("videoasr/submit", token, {"url": url}, polling=False)


def poll_alapi_video_transcript(task_id: str, token: str) -> dict:
    """Read an ALAPI transcript task; polling is documented as free."""
    return _alapi_request("videoasr/query", token, {"task_id": task_id}, polling=True)


def alapi_transcript_segments(data: dict) -> list[dict]:
    """Normalize ALAPI sentence timestamps (milliseconds) to workflow seconds."""
    sentences = data.get("sentences") or []
    if isinstance(sentences, str):
        try:
            sentences = json.loads(sentences)
        except (ValueError, TypeError):
            sentences = []
    segments = []
    if isinstance(sentences, list):
        for sentence in sentences:
            if not isinstance(sentence, dict):
                continue
            try:
                start = float(sentence.get("begin_time", 0)) / 1000
                end = float(sentence.get("end_time", 0)) / 1000
            except (ValueError, TypeError):
                continue
            text = str(sentence.get("text") or "").strip()
            if text and 0 <= start <= end:
                segments.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    if not segments:
        text = str(data.get("text") or "").strip()
        try:
            duration = float(data.get("duration") or 0)
        except (ValueError, TypeError):
            duration = 0
        if text and duration > 0:
            segments = [{"start": 0.0, "end": duration, "text": text}]
    return segments


def extract_public_video(
    url: str,
    *,
    audio: bool = False,
    max_duration_seconds: int = MAX_VIDEO_SECONDS,
    max_audio_bytes: int = MAX_AUDIO_BYTES,
) -> dict:
    """Use the dedicated public parser for Douyin and yt-dlp for other sites."""
    parsed_url = urlsplit(url)
    if parsed_url.hostname and parsed_url.hostname.lower().rstrip(".") in DOUYIN_HOSTS:
        return _extract_douyin_public_video(
            url,
            audio=audio,
            max_duration_seconds=max_duration_seconds,
            max_audio_bytes=max_audio_bytes,
        )
    try:
        import yt_dlp
    except ImportError as error:
        raise AIError("VIDEO_EXTRACTOR_UNAVAILABLE", "视频解析组件暂不可用。", False) from error

    metadata: dict = {}
    with tempfile.TemporaryDirectory(prefix="qingzhi-video-") as directory:
        path = Path(directory) / "audio.%(ext)s"

        def enforce_audio_limit(status: dict) -> None:
            if audio and (status.get("downloaded_bytes") or 0) > max_audio_bytes:
                raise AIError("VIDEO_AUDIO_TOO_LARGE", "视频音轨超过暂存大小上限。", False)

        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "ignoreerrors": False,
            "extractor_args": {"youtube": {"skip": ["hls", "dash"]}},
            "progress_hooks": [enforce_audio_limit],
            "max_filesize": max_audio_bytes if audio else None,
        }
        if audio:
            options.update({"format": "bestaudio/best", "outtmpl": str(path)})
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                metadata = ydl.extract_info(url, download=False)
                if metadata is None:
                    raise AIError("VIDEO_UNAVAILABLE", "该视频当前无法公开读取。", False)
                if metadata.get("_type") == "playlist":
                    raise AIError("VIDEO_INVALID_LINK", "请提交单个视频链接，暂不支持合集。", False)
                duration = float(metadata.get("duration") or 0)
                if metadata.get("is_live") or duration <= 0:
                    raise AIError("VIDEO_UNAVAILABLE", "当前视频没有可读取的固定时长内容。", False)
                if duration > max_duration_seconds:
                    raise AIError("VIDEO_TOO_LONG", "视频时长超过配置的处理上限。", False)
                if audio:
                    ydl.download([url])
                    files = [item for item in Path(directory).iterdir() if item.is_file()]
                    if len(files) != 1 or files[0].stat().st_size > max_audio_bytes:
                        raise AIError("VIDEO_AUDIO_TOO_LARGE", "视频音轨超过暂存大小上限。", False)
                    metadata["_audio_bytes"] = files[0].read_bytes()
        except AIError:
            raise
        except Exception as error:
            message = str(error).lower()
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
            platform = SUPPORTED_HOSTS.get(host)
            requires_auth = any(
                phrase in message
                for phrase in (
                    "fresh cookies",
                    "login required",
                    "please log in",
                    "sign in to",
                    "authentication required",
                    "verification required",
                    "verify your identity",
                )
            )
            if requires_auth:
                platform_name = {
                    "BILIBILI": "哔哩哔哩",
                    "DOUYIN": "抖音",
                    "XIAOHONGSHU": "小红书",
                }.get(platform, "视频平台")
                raise AIError(
                    "VIDEO_UNAVAILABLE",
                    f"{platform_name}要求验证或登录，当前无法匿名读取该视频。",
                    False,
                ) from error
            if platform == "XIAOHONGSHU" and any(
                marker in message
                for marker in ("no video formats found", "unsupported url", "http error 404")
            ):
                raise AIError(
                    "VIDEO_UNAVAILABLE",
                    "小红书没有向匿名访问提供可读取的视频内容；该笔记可能已失效或受到访问限制。",
                    False,
                ) from error
            raise AIError("VIDEO_UNAVAILABLE", "视频平台暂时无法读取该内容。", True) from error
    return metadata


def extract_douyin_audio_from_info(
    metadata: dict, *, max_duration_seconds: int, max_audio_bytes: int
) -> bytes:
    """Extract audio from already-resolved Douyin metadata without another API call."""
    return _extract_douyin_audio(
        metadata,
        max_duration_seconds=max_duration_seconds,
        max_audio_bytes=max_audio_bytes,
    )
