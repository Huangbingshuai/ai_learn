import socket

import httpx
import pytest

from app.worker.ai import AIError
from app.worker.webpage_fetch import SafeWebFetcher, _PublicNetworkBackend

ARTICLE = """<!doctype html><html><head><title>缓存策略</title></head><body>
<nav>首页 产品 关于 联系我们</nav><article><h1>缓存策略</h1>
<p>缓存是将计算或网络请求的结果保存在更靠近使用者的位置，以便后续请求能够更快地获取数据。</p>
<p>缓存可以降低源站负载并缩短响应时间。缓存失效策略用于控制数据何时需要重新获取。</p>
<p>常见策略包括基于时间的过期、主动失效和版本化资源。选择策略时需要考虑数据新鲜度和一致性。</p>
</article><footer>备案信息</footer></body></html>"""


def _client(handler):
    return httpx.MockTransport(handler)


def test_safe_fetcher_extracts_main_html_text_and_title():
    def respond(request):
        assert request.headers["User-Agent"] == "QingzhiWebpageReader/1.0"
        assert request.headers["Accept"].startswith("text/html")
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=ARTICLE)

    result = SafeWebFetcher(transport=_client(respond)).extract("https://example.com/article")
    assert result.url == "https://example.com/article"
    assert result.title == "缓存策略"
    assert "缓存可以降低源站负载" in result.text
    assert "备案信息" not in result.text


def test_safe_fetcher_revalidates_each_redirect_and_blocks_private_target():
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    fetcher = SafeWebFetcher(transport=_client(respond))
    with pytest.raises(AIError) as error:
        fetcher.fetch_html("https://example.com/redirect")
    assert error.value.code == "WEBPAGE_INVALID_LINK"
    assert calls == ["https://example.com/redirect"]


def test_safe_fetcher_follows_bounded_public_redirects():
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if len(calls) <= 3:
            return httpx.Response(302, headers={"location": f"/step-{len(calls)}"})
        return httpx.Response(302, headers={"location": "/step-4"})

    fetcher = SafeWebFetcher(transport=_client(respond))
    with pytest.raises(AIError) as error:
        fetcher.fetch_html("https://example.com/start")
    assert error.value.code == "WEBPAGE_REDIRECT_LIMIT"
    assert calls == [
        "https://example.com/start",
        "https://example.com/step-1",
        "https://example.com/step-2",
        "https://example.com/step-3",
    ]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"pdf"), "WEBPAGE_UNSUPPORTED_CONTENT"),
        (httpx.Response(200, headers={"content-type": "text/html"}, text="x" * (32 * 1024)), "WEBPAGE_TOO_LARGE"),
        (httpx.Response(200, headers={"content-type": "text/html"}, text="<html>verify you are human</html>"), "WEBPAGE_ACCESS_RESTRICTED"),
        (httpx.Response(403, headers={"content-type": "text/html"}, text="denied"), "WEBPAGE_ACCESS_RESTRICTED"),
    ],
)
def test_safe_fetcher_rejects_unsupported_large_or_challenged_pages(response, code):
    fetcher = SafeWebFetcher(transport=_client(lambda _request: response), max_bytes=16 * 1024)
    with pytest.raises(AIError) as error:
        fetcher.fetch_html("https://example.com/page")
    assert error.value.code == code


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("timeout"), httpx.ReadTimeout("timeout")])
def test_safe_fetcher_marks_timeouts_retryable(error):
    fetcher = SafeWebFetcher(transport=_client(lambda _request: (_ for _ in ()).throw(error)))
    with pytest.raises(AIError) as raised:
        fetcher.fetch_html("https://example.com/page")
    assert raised.value.code == "WEBPAGE_TIMEOUT"
    assert raised.value.retryable is True


@pytest.mark.parametrize(("status", "retryable"), [(503, True), (404, False)])
def test_safe_fetcher_classifies_http_failures(status, retryable):
    fetcher = SafeWebFetcher(
        transport=_client(lambda _request: httpx.Response(status, text="failure"))
    )
    with pytest.raises(AIError) as error:
        fetcher.fetch_html("https://example.com/page")
    assert error.value.code == "WEBPAGE_UNAVAILABLE"
    assert error.value.retryable is retryable


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.1.2", "::1", "fc00::1", "fe80::1"])
def test_pinned_network_backend_rejects_nonpublic_dns_answers(address):
    connected = []

    class Backend:
        def connect_tcp(self, *args, **kwargs):
            connected.append(args)
            return object()

    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    resolver = lambda *_args, **_kwargs: [(family, socket.SOCK_STREAM, 6, "", (address, 443))]
    backend = _PublicNetworkBackend(resolver=resolver, backend=Backend())
    with pytest.raises(OSError, match="non-public"):
        backend.connect_tcp("example.com", 443)
    assert connected == []


def test_pinned_network_backend_connects_to_the_validated_ip_literal():
    connected = []

    class Backend:
        def connect_tcp(self, *args, **kwargs):
            connected.append((args, kwargs))
            return "connected"

    resolver = lambda *_args, **_kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
    ]
    backend = _PublicNetworkBackend(resolver=resolver, backend=Backend())
    assert backend.connect_tcp("example.com", 443) == "connected"
    assert connected[0][0][0] == "93.184.216.34"
