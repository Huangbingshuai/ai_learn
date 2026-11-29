"""Retrieve traceable source passages through Tavily Search and Extract."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from urllib.parse import unquote_plus, urlsplit, urlunsplit

import httpx

from app.worker.ai import AIError

SEARCH_URL = "https://api.tavily.com/search"
EXTRACT_URL = "https://api.tavily.com/extract"
MIN_PASSAGES = 2
MAX_PASSAGES = 16
MAX_SEARCH_RESULTS = 6
MAX_EXTRACT_URLS = 3
CHUNKS_PER_SOURCE = 3
TRACKING_PARAMETERS = {"fbclid", "gclid", "mc_cid", "mc_eid", "msclkid"}
CHUNK_BOUNDARY = re.compile(r"\s*\[\.\.\.\]\s*")
EXCERPT_BOUNDARY = re.compile(r"\n+|(?<=[。！？；])\s*|(?<=[.!?;])\s+")


@dataclass(frozen=True)
class SearchURL:
    url: str
    title: str | None = None
    published_at: str | None = None


@dataclass(frozen=True)
class SearchResult:
    passages: list[dict[str, str]]
    urls: list[SearchURL]
    credits: int | None = None
    failed_urls: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class WebpageExtractResult:
    requested_url: str
    title: str | None
    raw_content: str
    credits: int | None
    failed: bool = False
    failure_reason: str | None = None


class SearchError(AIError):
    def __init__(
        self,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        configured: bool = True,
        failure_kind: str | None = None,
        code: str = "SEARCH_UNAVAILABLE",
        custom_message: str | None = None,
    ):
        message = custom_message or (
            "暂时无法检索资料，请稍后重试。" if configured else "资料检索暂未配置，请稍后再试。"
        )
        retryable = configured and (status is None or status in (408, 429, 434) or status >= 500)
        super().__init__(code, message, retryable)
        self.status = status
        self.retry_after = retry_after
        self.failure_kind = failure_kind or failure_kind_for(status, configured=configured)


def failure_kind_for(status: int | None, *, configured: bool = True) -> str:
    if not configured:
        return "configuration"
    if status is None:
        return "network"
    if status == 408:
        return "timeout"
    if status == 429:
        return "rate_limit"
    if status == 434:
        return "provider_capacity"
    if status in (400, 422):
        return "invalid_request"
    if status in (401, 403):
        return "credentials"
    if status >= 500:
        return "provider_server"
    return "provider_rejection"


def _source_url(value: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in (443, None)
            or "." not in host
            or host.lower().rstrip(".").endswith(
                (".localhost", ".local", ".internal", ".test", ".invalid")
            )
        ):
            return None
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
        try:
            ip_address(host)
        except ValueError:
            return urlunsplit(parsed._replace(fragment="")), host.removeprefix("www.")
    except ValueError:
        pass
    return None


def _validated_webpage_url(value: str) -> str | None:
    """Canonicalize a single public HTTP(S) URL for Tavily Extract."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not host
            or "%" in host
            or parsed.username
            or parsed.password
            or port not in (None, 80, 443)
            or host in {"localhost", "local", "internal"}
            or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid"))
        ):
            return None
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
        try:
            address = ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            return None
        if address is None and "." not in host:
            return None
        canonical_host = host
        if ":" in canonical_host and not canonical_host.startswith("["):
            canonical_host = f"[{canonical_host}]"
        netloc = canonical_host
        if port is not None and not (
            parsed.scheme.lower() == "http" and port == 80
        ) and not (parsed.scheme.lower() == "https" and port == 443):
            netloc = f"{netloc}:{port}"
        return urlunsplit(
            (parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, "")
        )
    except ValueError:
        return None


def _squash(value: str) -> str:
    return " ".join(value.split())


def _canonical_source(value: object) -> tuple[str, str] | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    source = _source_url(value)
    if source is None:
        return None
    url, organization = source
    parsed = urlsplit(url)
    parameters = []
    for parameter in parsed.query.split("&"):
        key = unquote_plus(parameter.partition("=")[0]).lower()
        if not key.startswith("utm_") and key not in TRACKING_PARAMETERS:
            parameters.append(parameter)
    canonical_url = urlunsplit(
        (parsed.scheme, parsed.hostname or "", parsed.path or "/", "&".join(parameters), "")
    )
    return canonical_url, organization


def _verified_excerpts(raw: str, content: str | None = None) -> Iterator[str]:
    normalized_raw = _squash(raw[:250_000]) if content is not None else None
    chunks = content[:6000] if content is not None else raw[:6000]
    for chunk in CHUNK_BOUNDARY.split(chunks):
        whole = _squash(chunk)
        candidates = [whole]
        if len(whole) > 1600 or (normalized_raw is not None and whole not in normalized_raw):
            candidates = [_squash(part) for part in EXCERPT_BOUNDARY.split(chunk)]
        for excerpt in candidates:
            if 16 <= len(excerpt) <= 1600 and (normalized_raw is None or excerpt in normalized_raw):
                yield excerpt


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        if value.isascii() and value.isdigit():
            return float(int(value))
        retry_at = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())


def _credits(body: dict) -> int | None:
    usage = body.get("usage")
    credits = usage.get("credits") if isinstance(usage, dict) else None
    return credits if type(credits) is int and credits >= 0 else None


def _collect_results(
    results: list, requested: set[str] | None = None
) -> tuple[list[dict[str, str]], list[SearchURL]]:
    passages: list[dict[str, str]] = []
    sources: dict[str, SearchURL] = {}
    seen: set[tuple[str, str]] = set()
    verified_at = datetime.now(UTC).date().isoformat()
    for item in results[:MAX_SEARCH_RESULTS]:
        if not isinstance(item, dict) or (source := _canonical_source(item.get("url"))) is None:
            continue
        url, organization = source
        if requested is not None and url not in requested:
            continue
        title = item.get("title")
        title = (title.strip()[:200] or None) if isinstance(title, str) else None
        published_at = item.get("published_date")
        published_at = published_at.strip() if isinstance(published_at, str) else None
        previous = sources.get(url, SearchURL(url))
        sources[url] = SearchURL(
            url, previous.title or title, previous.published_at or published_at
        )
        raw, content = item.get("raw_content"), item.get("content")
        if not isinstance(raw, str) or (requested is None and not isinstance(content, str)):
            continue
        count = 0
        for excerpt in _verified_excerpts(raw, content if requested is None else None):
            if len(passages) >= MAX_PASSAGES or count >= CHUNKS_PER_SOURCE:
                break
            key = (url, excerpt)
            if key in seen:
                continue
            seen.add(key)
            count += 1
            passages.append(
                {
                    "evidenceId": f"p{len(passages) + 1}",
                    "text": excerpt,
                    "sourceOrganization": organization,
                    "sourceUrl": url,
                    "verifiedAt": verified_at,
                }
            )
    for passage in passages:
        source = sources[passage["sourceUrl"]]
        passage["sourceTitle"] = source.title or passage["sourceOrganization"]
        if source.published_at:
            passage["sourcePublishedAt"] = source.published_at
    return passages, list(sources.values())


class TavilySearch:
    def __init__(self, api_key: str, timeout: float, transport: httpx.BaseTransport | None = None):
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport

    def search_one(
        self,
        query: str,
        *,
        depth: str = "basic",
        max_age_hours: int | None = None,
        preferred_domains: Sequence[str] = (),
        start_date: str | None = None,
        end_date: str | None = None,
        include_raw: bool = True,
    ) -> SearchResult:
        payload = {
            "query": query,
            "search_depth": depth,
            "max_results": MAX_SEARCH_RESULTS,
            "chunks_per_source": CHUNKS_PER_SOURCE,
            "include_raw_content": "text" if include_raw else False,
            "include_answer": False,
            "include_published_date": True,
            "include_usage": True,
            "auto_parameters": False,
        }
        if max_age_hours is not None:
            payload["max_age_hours"] = max_age_hours
        if start_date is not None:
            payload["start_date"] = start_date
        if end_date is not None:
            payload["end_date"] = end_date
        if preferred_domains:
            payload["include_domains"] = list(preferred_domains)
            payload["include_domains_mode"] = "prefer"
        body = self._request(SEARCH_URL, payload)
        passages, urls = _collect_results(body["results"])
        return SearchResult(passages, urls, _credits(body))

    def extract(self, urls: Sequence[str], query: str, *, depth: str = "basic") -> SearchResult:
        requested: dict[str, None] = {}
        for url in urls:
            if (source := _canonical_source(url)) is not None:
                requested[source[0]] = None
            if len(requested) == MAX_EXTRACT_URLS:
                break
        if not requested:
            return SearchResult([], [])
        body = self._request(
            EXTRACT_URL,
            {
                "urls": list(requested),
                "query": query,
                "chunks_per_source": CHUNKS_PER_SOURCE,
                "extract_depth": depth,
                "format": "text",
                "timeout": max(1, min(self._timeout, 60)),
                "include_usage": True,
            },
        )
        passages, sources = _collect_results(body["results"], set(requested))
        extracted: set[str] = set()
        for result in body["results"]:
            if not isinstance(result, dict) or not isinstance(result.get("raw_content"), str):
                continue
            source = _canonical_source(result.get("url"))
            if source and source[0] in requested:
                extracted.add(source[0])
        failed = body.get("failed_results")
        reported_failed = set()
        if isinstance(failed, list):
            for result in failed:
                if isinstance(result, dict) and (source := _canonical_source(result.get("url"))):
                    reported_failed.add(source[0])
        return SearchResult(
            passages,
            [source for source in sources if source.url in extracted],
            _credits(body),
            [url for url in requested if url in reported_failed or url not in extracted],
        )

    def extract_webpage(self, url: str, *, depth: str = "basic") -> WebpageExtractResult:
        """Extract one page as full text without search queries or passage chunking."""
        canonical = _validated_webpage_url(url)
        if canonical is None:
            raise SearchError(
                configured=False,
                code="WEBPAGE_INVALID_LINK",
                custom_message="请提交有效的公开 HTTP 或 HTTPS 网页链接。",
            )
        if depth not in {"basic", "advanced"}:
            raise ValueError("depth must be basic or advanced")
        body = self._request(
            EXTRACT_URL,
            {
                "urls": [canonical],
                "extract_depth": depth,
                "format": "text",
                "timeout": max(1, min(self._timeout, 60)),
                "include_usage": True,
            },
        )
        results = body.get("results", [])
        item = next((value for value in results if isinstance(value, dict)), None)
        failed_result = next(
            (
                value
                for value in body.get("failed_results", [])
                if isinstance(value, dict)
                and _validated_webpage_url(value.get("url", "")) == canonical
            ),
            None,
        ) if isinstance(body.get("failed_results", []), list) else None
        raw_content = item.get("raw_content") if item else None
        title = item.get("title") if item else None
        title = title.strip()[:300] or None if isinstance(title, str) else None
        if not isinstance(raw_content, str) or not raw_content.strip():
            return WebpageExtractResult(
                requested_url=canonical,
                title=title,
                raw_content="",
                credits=_credits(body),
                failed=True,
                failure_reason=(
                    str(failed_result.get("error", "extract_failed"))[:160]
                    if failed_result
                    else "empty_content"
                ),
            )
        return WebpageExtractResult(
            requested_url=canonical,
            title=title,
            raw_content=raw_content,
            credits=_credits(body),
            failed=failed_result is not None,
            failure_reason=(
                str(failed_result.get("error", "extract_failed"))[:160]
                if failed_result
                else None
            ),
        )

    def _request(self, endpoint: str, payload: dict) -> dict:
        if not self._api_key:
            raise SearchError(configured=False)
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                response = client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                )
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict) or not isinstance(body.get("results"), list):
                raise TypeError("Invalid search response")
        except httpx.HTTPStatusError as error:
            raise SearchError(
                status=error.response.status_code,
                retry_after=_retry_after(error.response.headers.get("Retry-After")),
            ) from None
        except (httpx.RequestError, TypeError, ValueError):
            raise SearchError() from None
        return body

    def search_batch(
        self,
        queries: list[str],
        *,
        depth: str = "advanced",
        max_age_hours: int | None = 24,
        start_date: str | None = None,
        end_date: str | None = None,
        preferred_domains: Sequence[str] = (),
        batch: dict | None = None,
        urls: Sequence[SearchURL] = (),
        persist=None,
        phase: str = "initial",
        extract_depth: str = "basic",
        task_id: str | int | None = None,
        batch_name: str | None = None,
    ):
        """Run the bounded Tavily batch policy used by the LangGraph workflow."""
        from app.worker.retrieval import search_terms
        from app.worker.search_policy import SearchBatchResult, execute_search_batch

        active_queries = search_terms(queries)
        state = batch if batch is not None else {"attempts": 0, "results": {}, "errors": {}}
        if not active_queries and not urls:
            return SearchBatchResult([], [], None)
        return execute_search_batch(
            self,
            batch=state,
            queries=active_queries,
            options={
                "depth": depth,
                "max_age_hours": max_age_hours,
                "start_date": start_date,
                "end_date": end_date,
                "preferred_domains": tuple(preferred_domains),
            },
            urls=urls,
            persist=persist,
            phase=phase,
            extract_depth=extract_depth,
            task_id=task_id,
            batch_name=batch_name,
        )

    def passages(self, queries: list[str]) -> list[dict]:
        result = self.search_batch(queries)
        if result.error and not result.passages:
            raise result.error
        return result.passages
