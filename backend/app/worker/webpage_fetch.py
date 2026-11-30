"""Bounded local HTML fallback with address-pinned public outbound connections."""

from __future__ import annotations

import ipaddress
import socket
import time
from dataclasses import dataclass
from urllib.parse import urljoin

import httpcore
import httpx
from trafilatura import extract_with_metadata

from app.worker.ai import AIError
from app.worker.search import _validated_webpage_url

MAX_HTML_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 3
MAX_EXTRACTION_SECONDS = 8.0
CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 12.0
TOTAL_FETCH_SECONDS = 25.0
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
USER_AGENT = "QingzhiWebpageReader/1.0"


class _PublicNetworkBackend:
    """Resolve once, reject any non-public answer, then connect to those IPs."""

    def __init__(self, resolver=socket.getaddrinfo, backend=None):
        self._resolver = resolver
        self._backend = backend or httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = self._resolver(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise OSError("Unable to resolve webpage host") from error
        resolved: list[str] = []
        for item in addresses:
            address = ipaddress.ip_address(item[4][0].split("%", 1)[0])
            if not address.is_global:
                raise OSError("Webpage host resolves to a non-public address")
            normalized = address.compressed
            if normalized not in resolved:
                resolved.append(normalized)
        if not resolved:
            raise OSError("Webpage host has no address")

        failures = []
        for address in resolved:
            try:
                return self._backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except OSError as error:
                failures.append(error)
        raise OSError("Unable to connect to webpage host") from failures[-1]

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise OSError("Unix sockets are not supported for webpage fetching")

    def sleep(self, seconds):
        return self._backend.sleep(seconds)


class _PublicHTTPTransport(httpx.HTTPTransport):
    """HTTPX transport that pins TCP connections to validated DNS answers."""

    def __init__(self):
        super().__init__(trust_env=False, http1=True, http2=False, retries=0)
        # httpx 0.x exposes no public NetworkBackend parameter. Replace its
        # underlying httpcore pool while retaining HTTPX request/response handling.
        old_pool = self._pool
        self._pool = httpcore.ConnectionPool(
            ssl_context=old_pool._ssl_context,
            max_connections=4,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=_PublicNetworkBackend(),
        )
        old_pool.close()


@dataclass(frozen=True)
class WebpageContent:
    url: str
    title: str
    text: str


class SafeWebFetcher:
    def __init__(self, *, transport=None, max_bytes: int = MAX_HTML_BYTES):
        self._transport = transport
        self._max_bytes = max_bytes

    def fetch_html(self, url: str) -> tuple[str, str]:
        canonical = _validated_webpage_url(url)
        if canonical is None:
            raise AIError("WEBPAGE_INVALID_LINK", "请提交有效的公开网页链接。", False)
        deadline = time.monotonic() + TOTAL_FETCH_SECONDS
        current = canonical
        for redirect_count in range(MAX_REDIRECTS + 1):
            timeout = httpx.Timeout(
                connect=CONNECT_TIMEOUT_SECONDS,
                read=READ_TIMEOUT_SECONDS,
                write=5.0,
                pool=5.0,
            )
            try:
                with httpx.Client(
                    timeout=timeout,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport or _PublicHTTPTransport(),
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
                    },
                ) as client, client.stream("GET", current) as response:
                        if response.status_code in REDIRECT_STATUSES:
                            location = response.headers.get("Location")
                            if redirect_count == MAX_REDIRECTS or not location:
                                raise AIError(
                                    "WEBPAGE_REDIRECT_LIMIT",
                                    "网页跳转次数过多，无法安全读取。",
                                    False,
                                )
                            target = _validated_webpage_url(urljoin(current, location))
                            if target is None:
                                raise AIError(
                                    "WEBPAGE_INVALID_LINK",
                                    "网页跳转到不可访问的地址，已停止读取。",
                                    False,
                                )
                            current = target
                            continue
                        if response.status_code in {401, 403, 407}:
                            raise AIError(
                                "WEBPAGE_ACCESS_RESTRICTED",
                                "页面需要登录或权限验证，请粘贴正文后再生成。",
                                False,
                            )
                        response.raise_for_status()
                        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                        if content_type not in {"text/html", "application/xhtml+xml"}:
                            raise AIError(
                                "WEBPAGE_UNSUPPORTED_CONTENT",
                                "链接内容不是可读取的 HTML 网页，请粘贴正文后再生成。",
                                False,
                            )
                        content_length = response.headers.get("Content-Length")
                        if content_length and content_length.isdigit() and int(content_length) > self._max_bytes:
                            raise AIError(
                                "WEBPAGE_TOO_LARGE",
                                "网页内容超过读取上限，请粘贴需要学习的正文。",
                                False,
                            )
                        chunks = bytearray()
                        for chunk in response.iter_bytes(64 * 1024):
                            if len(chunks) + len(chunk) > self._max_bytes:
                                raise AIError(
                                    "WEBPAGE_TOO_LARGE",
                                    "网页内容超过读取上限，请粘贴需要学习的正文。",
                                    False,
                                )
                            chunks.extend(chunk)
                            if time.monotonic() >= deadline:
                                raise AIError("WEBPAGE_TIMEOUT", "读取网页超时，请稍后重试。", True)
                        html = bytes(chunks).decode(response.encoding or "utf-8", errors="replace")
                        if _looks_like_challenge(html):
                            raise AIError(
                                "WEBPAGE_ACCESS_RESTRICTED",
                                "页面要求完成验证，无法自动读取，请粘贴正文后再生成。",
                                False,
                            )
                        return current, html
            except AIError:
                raise
            except httpx.TimeoutException as error:
                raise AIError("WEBPAGE_TIMEOUT", "读取网页超时，请稍后重试。", True) from error
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                retryable = status >= 500 or status in {408, 429}
                raise AIError(
                    "WEBPAGE_UNAVAILABLE",
                    "暂时无法读取该网页，请稍后重试或粘贴正文。",
                    retryable,
                ) from error
            except (httpx.RequestError, OSError, UnicodeError) as error:
                raise AIError("WEBPAGE_UNAVAILABLE", "暂时无法读取该网页，请稍后重试。", True) from error
        raise AIError("WEBPAGE_REDIRECT_LIMIT", "网页跳转次数过多，无法安全读取。", False)

    def extract(self, url: str) -> WebpageContent:
        fetched_url, html = self.fetch_html(url)
        started = time.monotonic()
        try:
            document = extract_with_metadata(
                html,
                url=fetched_url,
                include_comments=False,
                include_tables=True,
                output_format="txt",
            )
        except Exception as error:
            raise AIError("WEBPAGE_CONTENT_UNAVAILABLE", "网页正文解析失败，请粘贴正文后再试。", False) from error
        if time.monotonic() - started > MAX_EXTRACTION_SECONDS:
            raise AIError("WEBPAGE_TIMEOUT", "网页正文处理超时，请稍后重试。", True)
        text = " ".join(document.text.split()) if document and document.text else ""
        if len(text) < 80:
            raise AIError(
                "WEBPAGE_CONTENT_UNAVAILABLE",
                "没有读取到足够的网页正文，请粘贴正文或更换链接。",
                False,
            )
        title = (document.title.strip() if document and document.title else "")[:300]
        return WebpageContent(fetched_url, title, text)


def _looks_like_challenge(html: str) -> bool:
    sample = html[:100_000].lower()
    return any(
        marker in sample
        for marker in (
            "captcha",
            "cf-challenge",
            "verify you are human",
            "checking your browser",
        )
    )
