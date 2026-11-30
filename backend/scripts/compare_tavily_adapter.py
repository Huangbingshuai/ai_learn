"""Compare the Worker and the pinned LangChain Tavily tools with mock HTTP."""

import json
import tomllib
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

import httpx
from langchain_tavily import TavilyExtract as LangChainExtract
from langchain_tavily import TavilySearch as LangChainSearch
from langsmith import tracing_context
from packaging.utils import canonicalize_name
from requests import PreparedRequest, Response
from requests.exceptions import ReadTimeout

from app.worker.search import SearchError, TavilySearch

MOCK_KEY = "mock-comparison-key"
HOST = "https://api.tavily.com"
QUERY = "asyncio TaskGroup exception safety in Python 3.12"
URL = "https://docs.python.org/3.12/library/asyncio-task.html"
FAILED_URL = "https://peps.python.org/pep-0654/"
TEXT = (
    "When any task fails with an exception other than CancelledError, the remaining tasks "
    "in the group are cancelled and the group waits for them to finish."
)
HTTP_TIMEOUT = 3.0


def check_lock() -> None:
    lock = Path(__file__).resolve().parents[1] / "uv.lock"
    versions = {}
    for entry in tomllib.loads(lock.read_text())["package"]:
        versions.setdefault(entry["name"], set()).add(entry["version"])
    installed = {canonicalize_name(dist.metadata["Name"]) for dist in metadata.distributions()}
    common = installed & versions.keys()
    changed = {
        name: metadata.version(name)
        for name in common
        if metadata.version(name) not in versions[name]
    }
    assert not changed, changed
    assert metadata.version("langchain-tavily") == "0.2.18"
    print(f"Lock compatibility: {len(common)} shared versions retained")
    print(
        "Isolated additions:", {name: metadata.version(name) for name in sorted(installed - common)}
    )


class MockHTTP:
    """Use the same response at the transport boundary of both clients."""

    def __init__(self, endpoint: str, body: dict, status: int | None = 200) -> None:
        self.endpoint = endpoint
        self.body = body
        self.status = status
        self.headers = {"Retry-After": "17"} if status in (429, 434) else {}
        self.worker_payload = {}
        self.langchain_payload = {}

    def httpx(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and str(request.url) == f"{HOST}/{self.endpoint}"
        assert request.headers["Authorization"] == f"Bearer {MOCK_KEY}"
        assert request.extensions["timeout"] == dict.fromkeys(
            ("connect", "read", "write", "pool"), HTTP_TIMEOUT
        )
        self.worker_payload = json.loads(request.content)
        if self.status is None:
            raise httpx.ReadTimeout("simulated read timeout", request=request)
        return httpx.Response(self.status, json=self.body, headers=self.headers)

    def requests(self, request: PreparedRequest, **kwargs) -> Response:
        assert request.method == "POST" and request.url == f"{HOST}/{self.endpoint}"
        assert request.headers["Authorization"] == f"Bearer {MOCK_KEY}"
        assert kwargs["timeout"] is None
        self.langchain_payload = json.loads(request.body)
        if self.status is None:
            raise ReadTimeout("simulated read timeout")
        response = Response()
        response.status_code = self.status
        response.headers.update(self.headers)
        response._content = json.dumps(self.body).encode()
        return response

    def compare(self):
        worker = TavilySearch(MOCK_KEY, HTTP_TIMEOUT, transport=httpx.MockTransport(self.httpx))
        try:
            if self.endpoint == "search":
                direct = worker.search_one(
                    QUERY,
                    depth="advanced",
                    max_age_hours=24,
                    preferred_domains=("docs.python.org",),
                    start_date="2024-01-01",
                    end_date="2024-12-31",
                )
            else:
                direct = worker.extract([URL, FAILED_URL], QUERY)
        except SearchError as error:
            direct = error

        payload = self.worker_payload.copy()
        if self.endpoint == "search":
            constructor = (
                "auto_parameters",
                "include_answer",
                "include_raw_content",
                "include_usage",
                "max_results",
            )
            tool_type = LangChainSearch
            for field in ("exclude_domains", "include_images", "topic"):
                payload.setdefault(field, None)
        else:
            constructor = ("chunks_per_source", "format", "include_usage")
            tool_type = LangChainExtract
            payload.setdefault("include_images", None)
        settings = {field: payload.pop(field) for field in constructor if field in payload}
        tool = tool_type(tavily_api_key=MOCK_KEY, **settings)
        with patch("requests.sessions.Session.send", side_effect=self.requests) as send:
            wrapped = tool.invoke(payload)
            assert send.call_count == 1
        assert self.langchain_payload == self.worker_payload, (
            self.langchain_payload,
            self.worker_payload,
        )
        return direct, wrapped


def check_search() -> None:
    search = MockHTTP(
        "search",
        {
            "results": [
                {
                    "url": URL,
                    "title": "Task groups",
                    "content": TEXT,
                    "raw_content": TEXT,
                    "score": 0.9,
                }
            ],
            "usage": {"credits": 2},
        },
    )
    direct, wrapped = search.compare()
    assert direct.credits == wrapped["usage"]["credits"] == 2 and len(direct.passages) == 1
    assert (
        search.worker_payload.items()
        >= {
            "query": QUERY,
            "search_depth": "advanced",
            "max_age_hours": 24,
            "include_domains": ["docs.python.org"],
            "include_domains_mode": "prefer",
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "chunks_per_source": 3,
            "include_published_date": True,
            "include_usage": True,
        }.items()
    )
    print("Search JSON:", json.dumps(search.worker_payload, sort_keys=True))

    direct, wrapped = MockHTTP("search", {"results": [], "usage": {"credits": 2}}).compare()
    assert direct.credits == 2 and not direct.passages
    assert isinstance(wrapped, str) and wrapped.startswith("No search results found")
    print("Empty Search: Worker retains usage, LangChain returns suggestions")


def check_extract() -> None:
    failures = [{"url": FAILED_URL, "error": "Page unavailable"}]
    extract = MockHTTP(
        "extract",
        {
            "results": [{"url": URL, "raw_content": TEXT}],
            "failed_results": failures,
            "usage": {"credits": 1},
        },
    )
    direct, wrapped = extract.compare()
    assert direct.credits == wrapped["usage"]["credits"] == 1 and len(direct.passages) == 1
    assert direct.failed_urls == [FAILED_URL] and wrapped["failed_results"] == failures
    assert (
        extract.worker_payload.items()
        >= {
            "urls": [URL, FAILED_URL],
            "query": QUERY,
            "chunks_per_source": 3,
            "timeout": HTTP_TIMEOUT,
            "include_usage": True,
        }.items()
    )
    print("Extract JSON:", json.dumps(extract.worker_payload, sort_keys=True))
    print("Partial Extract: both preserve successes, usage and failed URLs")

    failures.append({"url": URL, "error": "Page unavailable"})
    direct, wrapped = MockHTTP(
        "extract", {"results": [], "failed_results": failures, "usage": {"credits": 0}}
    ).compare()
    assert not direct.passages and direct.credits == 0
    assert set(direct.failed_urls) == {URL, FAILED_URL}
    assert isinstance(wrapped, str) and wrapped.startswith("No extracted results found")
    print("Empty Extract: Worker retains usage and failed URLs, LangChain returns suggestions")


def check_errors() -> None:
    for endpoint in ("search", "extract"):
        for status in (429, 434):
            direct, wrapped = MockHTTP(endpoint, {"detail": {"error": "Busy"}}, status).compare()
            assert isinstance(direct, SearchError)
            assert direct.status == status and direct.retry_after == 17
            error = wrapped["error"]
            assert isinstance(error, ValueError) and str(error) == f"Error {status}: Busy"
            assert not hasattr(error, "response")
        direct, wrapped = MockHTTP(endpoint, {}, status=None).compare()
        assert isinstance(direct, SearchError) and direct.status is None and direct.retryable
        assert isinstance(wrapped["error"], ReadTimeout)
        print(f"{endpoint}: 429/434 Retry-After retained by Worker, transport timeouts differ")


def check_tool_configuration() -> None:
    search_response = MockHTTP("search", {"results": [{"url": URL}]})
    search = LangChainSearch(tavily_api_key=MOCK_KEY, search_depth="basic")
    extract = LangChainExtract(tavily_api_key=MOCK_KEY, chunks_per_source=1)
    with patch("requests.sessions.Session.send", side_effect=search_response.requests) as send:
        search.invoke({"query": QUERY, "search_depth": "advanced"})
        assert search_response.langchain_payload["search_depth"] == "basic"
        assert search_response.langchain_payload["include_images"] is False
        search_error = search.invoke({"query": QUERY, "include_usage": True})["error"]
        extract_error = extract.invoke({"urls": [URL], "chunks_per_source": 2})["error"]
        assert isinstance(search_error, ValueError) and isinstance(extract_error, TypeError)
        assert send.call_count == 1
    print("LangChain configuration: constructor precedence and invocation restrictions confirmed")


def main() -> None:
    check_lock()
    with tracing_context(enabled=False):
        check_search()
        check_extract()
        check_errors()
        check_tool_configuration()


if __name__ == "__main__":
    main()
