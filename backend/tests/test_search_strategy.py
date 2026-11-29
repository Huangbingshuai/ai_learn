import json
from dataclasses import asdict
from datetime import date

import httpx
import pytest

from app.worker.ai import AIError
from app.worker.retrieval import TopicPlan, applicable_passages
from app.worker.search import SEARCH_URL, SearchResult, SearchURL, TavilySearch
from app.worker.search_policy import SearchBatchResult, execute_search_batch


def test_search_defaults_to_basic_with_raw_verification_and_provider_cache():
    def respond(request):
        assert str(request.url) == SEARCH_URL
        assert request.headers["Authorization"] == "Bearer test-token"
        assert json.loads(request.content) == {
            "query": "地轴倾斜",
            "search_depth": "basic",
            "max_results": 6,
            "chunks_per_source": 3,
            "include_raw_content": "text",
            "include_answer": False,
            "include_published_date": True,
            "include_usage": True,
            "auto_parameters": False,
        }
        return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))

    result = search.search_one("地轴倾斜")

    assert result.credits == 1
    assert result.passages == []
    assert result.urls == []


def test_search_distinguishes_publication_dates_cache_age_and_source_preferences():
    def respond(request):
        payload = json.loads(request.content)
        assert payload["query"] == "sample"
        assert payload["search_depth"] == "advanced"
        assert payload["max_results"] == 6
        assert payload["chunks_per_source"] == 3
        assert payload["include_raw_content"] is False
        assert payload["include_answer"] is False
        assert payload["include_published_date"] is True
        assert payload["include_usage"] is True
        assert payload["auto_parameters"] is False
        assert payload["start_date"] == "2026-10-01"
        assert payload["end_date"] == "2026-11-01"
        assert payload["max_age_hours"] == 48
        assert payload["include_domains"] == ["example.org"]
        assert payload["include_domains_mode"] == "prefer"
        return httpx.Response(200, json={"results": [], "usage": {"credits": 2}})

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))

    result = search.search_one(
        "sample",
        depth="advanced",
        max_age_hours=48,
        preferred_domains=("example.org",),
        start_date="2026-10-01",
        end_date="2026-11-01",
        include_raw=False,
    )

    assert result.credits == 2


def test_quiz_v2_and_graph_use_the_same_normalized_search_batch_result():
    source = "https://science.example.org/tilt"
    text = "Earth's axis is tilted relative to its orbital plane."
    calls = 0

    def respond(request):
        nonlocal calls
        calls += 1
        payload = json.loads(request.content)
        assert payload["query"] in {"地轴倾斜", "季节形成"}
        assert payload["search_depth"] == "advanced"
        if payload["query"] == "季节形成":
            return httpx.Response(503, json={"detail": "temporary"})
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": source,
                        "title": "Earth science",
                        "content": text,
                        "raw_content": text,
                        "published_date": "2026-11-01",
                        "score": 0.9,
                    }
                ],
                "usage": {"credits": 2},
            },
        )

    transport = httpx.MockTransport(respond)
    search = TavilySearch("test-token", 1, transport)
    legacy = search.search_batch(["地轴倾斜", "季节形成"], depth="advanced", max_age_hours=24)
    graph = execute_search_batch(
        search,
        batch={"attempts": 0, "results": {}, "errors": {}},
        queries=["地轴倾斜", "季节形成"],
        options={"depth": "advanced", "max_age_hours": 24},
    )

    assert isinstance(legacy, SearchBatchResult)
    assert isinstance(graph, SearchBatchResult)
    assert legacy.passages == graph.passages
    assert legacy.urls == graph.urls
    assert legacy.reported_credits == graph.reported_credits == 2
    assert legacy.error is not None and legacy.error.status == 503
    assert graph.error is not None and graph.error.status == 503
    assert legacy.error.retryable and graph.error.retryable
    assert calls == 4


@pytest.mark.parametrize(
    ("scenario", "queries", "expected"),
    [
        ("partial", ["first", "second"], ("provider_server", True, 1)),
        ("rate_limit", ["first"], ("rate_limit", True, 0)),
        ("capacity", ["first"], (None, False, 1)),
        ("credentials", ["first"], ("credentials", False, 0)),
        ("mixed_failures", ["first", "second"], ("provider_server", True, 0)),
        ("insufficient", ["first"], (None, False, 0)),
        ("budget", ["first"], ("budget", False, 0)),
    ],
)
def test_quiz_v2_and_graph_share_failure_and_budget_routing(scenario, queries, expected):
    def run(entrypoint):
        calls = []
        capacity_attempts = 0

        def respond(request):
            nonlocal capacity_attempts
            payload = json.loads(request.content)
            calls.append(payload)
            if scenario == "partial" and payload["query"] == "second":
                return httpx.Response(503, json={"detail": "temporary"})
            if scenario == "rate_limit":
                return httpx.Response(429, headers={"Retry-After": "9"}, json={"detail": "slow"})
            if scenario == "capacity":
                capacity_attempts += 1
                if capacity_attempts == 1:
                    return httpx.Response(434, json={"detail": "capacity"})
            if scenario == "credentials":
                return httpx.Response(401, json={"detail": "denied"})
            if scenario == "mixed_failures":
                status = 401 if payload["query"] == "first" else 503
                return httpx.Response(status, json={"detail": "unavailable"})
            if scenario == "insufficient":
                return httpx.Response(200, json={"results": [], "usage": {"credits": 1}})
            fact = "A reliable source passage with enough text to support the query."
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://science.example.org/topic",
                            "title": "Science source",
                            "content": fact,
                            "raw_content": fact,
                        }
                    ],
                    "usage": {"credits": 2},
                },
            )

        search = TavilySearch("test-token", 1, httpx.MockTransport(respond))
        batch = {"attempts": 0, "results": {}, "errors": {}}
        persist = (lambda _current: False) if scenario == "budget" else None
        options = {"depth": "advanced", "max_age_hours": 24}
        if entrypoint == "quiz-v2":
            result = search.search_batch(
                queries, batch=batch, persist=persist, depth="advanced", max_age_hours=24
            )
        else:
            result = execute_search_batch(
                search, batch=batch, queries=queries, options=options, persist=persist
            )
        return result, calls

    quiz_v2, quiz_calls = run("quiz-v2")
    graph, graph_calls = run("graph")
    expected_kind, expected_retryable, expected_passages = expected

    def signature(result):
        return (
            [row["text"] for row in result.passages],
            result.error.failure_kind if result.error else None,
            result.error.retryable if result.error else False,
            result.error.retry_after if result.error else None,
            result.request_count,
            result.reserved_credits,
        )

    assert signature(quiz_v2) == signature(graph)
    assert len(quiz_v2.passages) == expected_passages
    assert (quiz_v2.error.failure_kind if quiz_v2.error else None) == expected_kind
    assert (quiz_v2.error.retryable if quiz_v2.error else False) is expected_retryable
    assert quiz_calls == graph_calls
    if scenario == "budget":
        assert not quiz_calls and quiz_v2.reserved_credits == 0
    if scenario == "capacity":
        assert len(quiz_calls) == 2
        assert "max_age_hours" in quiz_calls[0] and "max_age_hours" not in quiz_calls[1]


def test_search_batch_resume_reuses_success_and_retries_only_failed_query():
    calls = []
    attempts = {"季节形成": 0}

    def respond(request):
        query = json.loads(request.content)["query"]
        calls.append(query)
        if query == "季节形成":
            attempts[query] += 1
            if attempts[query] == 1:
                return httpx.Response(503, json={"detail": "temporary"})
        fact = f"Verified source passage for {query} explains the seasonal process."
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": f"https://science.example.org/{len(calls)}",
                        "title": "Earth science",
                        "content": fact,
                        "raw_content": fact,
                    }
                ],
                "usage": {"credits": 2},
            },
        )

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))
    batch = {"attempts": 0, "results": {}, "errors": {}}
    persisted = []

    first = execute_search_batch(
        search,
        batch=batch,
        queries=["地轴倾斜", "季节形成"],
        options={"depth": "advanced"},
        persist=lambda current: persisted.append(json.loads(json.dumps(current))),
    )

    assert first.error is not None and first.error.retryable
    assert len(first.passages) == 1
    assert batch["results"].keys() == {"地轴倾斜"}
    assert persisted and persisted[-1]["results"].keys() == {"地轴倾斜"}

    resumed = execute_search_batch(
        search,
        batch=batch,
        queries=["地轴倾斜", "季节形成"],
        options={"depth": "advanced"},
        persist=lambda current: persisted.append(json.loads(json.dumps(current))),
    )

    assert resumed.error is None
    assert len(resumed.passages) == 2
    assert calls == ["地轴倾斜", "季节形成", "季节形成"]
    assert batch["query_attempts"] == {"地轴倾斜": 1, "季节形成": 2}


def test_search_batch_reads_legacy_checkpoint_without_new_policy_fields():
    fact = "A retained source passage from the previous checkpoint remains available."
    retained = SearchResult(
        passages=[
            {
                "evidenceId": "p1",
                "text": fact,
                "sourceOrganization": "science.example.org",
                "sourceUrl": "https://science.example.org/axis",
                "sourceTitle": "Earth science",
                "verifiedAt": "2026-11-27",
            }
        ],
        urls=[SearchURL("https://science.example.org/axis", "Earth science")],
        credits=2,
    )
    calls = []

    def respond(request):
        calls.append(json.loads(request.content)["query"])
        return httpx.Response(200, json={"results": [], "usage": {"credits": 2}})

    legacy_batch = {
        "queries": ["地轴倾斜", "季节形成"],
        "attempts": 1,
        "results": {"地轴倾斜": json.loads(json.dumps(asdict(retained)))},
        "errors": {},
    }
    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))

    result = execute_search_batch(
        search,
        batch=legacy_batch,
        queries=legacy_batch["queries"],
        options={"depth": "advanced"},
    )

    assert result.passages[0]["text"] == fact
    assert calls == ["季节形成"]
    assert legacy_batch["query_attempts"] == {"季节形成": 1}


def test_capacity_fallback_removes_cache_age_but_keeps_date_and_source_filters():
    payloads = []

    def respond(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if len(payloads) == 1:
            return httpx.Response(434, json={"detail": "capacity"})
        fact = "This older source passage is outside the requested publication window."
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.org/old-report",
                        "title": "Older report",
                        "content": fact,
                        "raw_content": fact,
                        "published_date": "2024-01-01",
                    }
                ],
                "usage": {"credits": 2},
            },
        )

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))
    plan = TopicPlan(
        title="近期研究",
        scope="指定发布时间内的研究",
        queries=["近期研究"],
        needsClarification=False,
        focusAreas=["研究结果"],
        freshness="publication_window",
        startDate="2026-01-01",
        endDate="2026-10-01",
        preferredDomains=["example.org"],
    )
    result = execute_search_batch(
        search,
        batch={"attempts": 0, "results": {}, "errors": {}},
        queries=plan.queries,
        options={
            "depth": "advanced",
            "max_age_hours": 24,
            "start_date": plan.startDate,
            "end_date": plan.endDate,
            "preferred_domains": ("example.org",),
        },
    )

    assert result.error is None and len(payloads) == 2
    assert payloads[0]["max_age_hours"] == 24
    assert "max_age_hours" not in payloads[1]
    for payload in payloads:
        assert payload["start_date"] == "2026-01-01"
        assert payload["end_date"] == "2026-10-01"
        assert payload["include_domains"] == ["example.org"]
    assert applicable_passages(plan, result.passages, date(2026, 11, 27)) == []


def test_search_keeps_exact_complementary_passages_and_rawless_candidates():
    fact = "Earth's tilt is about 23.4 degrees."
    table = "| Earth | 365.25 days | 23.4 degrees |"
    other_fact = "The poles receive continuous daylight during part of their summers."
    invention = "Earth's tilt is always exactly 25 degrees."
    url = "https://science.example.org/orbit?edition=2024&lang=en"
    body = {
        "results": [
            {
                "url": f"{url}&utm_source=search#intro",
                "title": "Orbit guide",
                "content": f"{invention}\n{fact}\n{table}",
                "raw_content": "Guide\nEarth's tilt is about 23.4\n degrees.\n" + table,
                "published_date": "2026-10-15T12:00:00Z",
                "score": 0.85,
            },
            {
                "url": f"{url}&fbclid=tracking",
                "title": "Orbit guide",
                "content": f"{fact} [...] {other_fact}",
                "raw_content": f"{fact}\n{other_fact}",
                "score": 0.70,
            },
            {
                "url": "https://space.example.net/chapter",
                "title": "Chapter",
                "content": invention,
                "raw_content": None,
                "published_date": "2026-10-01",
                "score": 0.68,
            },
            {
                "url": "https://127.0.0.1/internal",
                "title": "Private page",
                "content": fact,
                "raw_content": fact,
                "score": 0.99,
            },
        ],
        "answer": invention,
        "usage": {"credits": 1},
    }
    search = TavilySearch(
        "test-token", 1, httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )

    result = search.search_one("Earth's orbit")

    assert [(source.url, source.title) for source in result.urls] == [
        (url, "Orbit guide"),
        ("https://space.example.net/chapter", "Chapter"),
    ]
    assert [(item["sourceUrl"], item["text"]) for item in result.passages] == [
        (url, fact),
        (url, table),
        (url, other_fact),
    ]
    assert result.urls[1].published_at == "2026-10-01"
    assert {item["sourcePublishedAt"] for item in result.passages} == {"2026-10-15T12:00:00Z"}


def test_extract_keeps_partial_success_and_limits_to_validated_distinct_urls():
    valid = "https://science.example.org/orbit?lang=en"
    inaccessible = "https://science.example.org/supplement"
    missing = "https://space.example.net/chapter"
    extra = "https://space.example.net/other"
    fact = "Earth's tilt is about 23.4 degrees."

    def respond(request):
        assert str(request.url) == "https://api.tavily.com/extract"
        assert json.loads(request.content) == {
            "urls": [valid, inaccessible, missing],
            "query": "Earth's tilt",
            "chunks_per_source": 3,
            "extract_depth": "basic",
            "format": "text",
            "timeout": 12,
            "include_usage": True,
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": f"{valid}&gclid=tracking#intro", "raw_content": fact},
                    {"url": extra, "raw_content": "Text from a URL outside this request."},
                ],
                "failed_results": [{"url": inaccessible, "error": "unavailable"}],
                "usage": {"credits": 0},
            },
        )

    search = TavilySearch("test-token", 12, httpx.MockTransport(respond))

    result = search.extract(
        ["https://127.0.0.1/a", f"{valid}&utm_term=history", valid, inaccessible, missing, extra],
        "Earth's tilt",
    )

    assert result.credits == 0
    assert result.failed_urls == [inaccessible, missing]
    assert [source.url for source in result.urls] == [valid]
    assert [(item["sourceUrl"], item["text"]) for item in result.passages] == [(valid, fact)]


@pytest.mark.parametrize("depth", ["basic", "advanced"])
def test_extract_webpage_preserves_full_single_page_result_without_query(depth):
    url = "https://example.com/article"
    raw_content = "完整网页正文。" * 1500

    def respond(request):
        assert str(request.url) == "https://api.tavily.com/extract"
        assert json.loads(request.content) == {
            "urls": [url],
            "extract_depth": depth,
            "format": "text",
            "timeout": 12,
            "include_usage": True,
        }
        return httpx.Response(
            200,
            json={
                "results": [{"url": url, "title": "  页面标题 ", "raw_content": raw_content}],
                "failed_results": [],
                "usage": {"credits": 2},
            },
        )

    result = TavilySearch("test-token", 12, httpx.MockTransport(respond)).extract_webpage(
        url, depth=depth
    )
    assert result.requested_url == url
    assert result.title == "页面标题"
    assert result.raw_content == raw_content
    assert result.credits == 2
    assert result.failed is False
    assert result.failure_reason is None


def test_extract_webpage_preserves_provider_failure_and_empty_result_state():
    url = "https://example.com/blocked"
    responses = iter(
        [
            {
                "results": [],
                "failed_results": [{"url": url, "error": "challenge page"}],
                "usage": {"credits": 1},
            },
            {"results": [{"url": url, "title": "Blocked", "raw_content": "  "}], "usage": {"credits": 0}},
        ]
    )
    search = TavilySearch(
        "test-token",
        1,
        httpx.MockTransport(lambda _: httpx.Response(200, json=next(responses))),
    )

    failed = search.extract_webpage(url)
    assert failed.failed is True
    assert failed.failure_reason == "challenge page"
    assert failed.credits == 1
    empty = search.extract_webpage(url)
    assert empty.failed is True
    assert empty.failure_reason == "empty_content"
    assert empty.credits == 0


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/page",
        "https://user:password@example.com/page",
        "http://127.0.0.1/private",
        "http://[::1]/private",
        "http://localhost/",
    ],
)
def test_extract_webpage_rejects_invalid_or_nonpublic_urls_before_request(url):
    requested = False

    def respond(_request):
        nonlocal requested
        requested = True
        return httpx.Response(200, json={"results": []})

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))
    with pytest.raises(AIError) as error:
        search.extract_webpage(url)
    assert error.value.code == "WEBPAGE_INVALID_LINK"
    assert requested is False


def test_zero_extract_usage_still_tracks_successful_urls_and_reserved_credit():
    url = "https://science.example.org/short-page"
    search = TavilySearch(
        "test-token",
        1,
        httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "results": [{"url": url, "raw_content": "short but successfully fetched"}],
                    "failed_results": [],
                    "usage": {"credits": 0},
                },
            )
        ),
    )

    result = search.search_batch(
        ["source fact"],
        urls=[SearchURL(url)],
    )

    assert result.reported_credits == 0
    assert result.reserved_credits == 1
    assert result.successful_extract_urls == 1
    assert result.urls[0].url == url


def test_search_failure_logs_task_cost_and_error_without_query_or_key(caplog):
    search = TavilySearch(
        "private-api-key",
        1,
        httpx.MockTransport(lambda _: httpx.Response(500, json={"detail": "upstream"})),
    )

    result = search.search_batch(
        ["private user topic"],
        depth="advanced",
        batch_name="initial",
        task_id="generation-123",
    )

    assert result.error is not None and result.error.failure_kind == "provider_server"
    assert "generation-123" in caplog.text
    assert "failure_kind=provider_server" in caplog.text
    assert "status=500" in caplog.text
    assert "reserved_credits=2" in caplog.text
    assert "private user topic" not in caplog.text
    assert "private-api-key" not in caplog.text


@pytest.mark.parametrize(
    ("status", "header", "expected_delay", "retryable", "failure_kind"),
    [
        (408, None, None, True, "timeout"),
        (429, "8", 8, True, "rate_limit"),
        (429, "Sun, 06 Nov 1994 08:49:37 GMT", 0, True, "rate_limit"),
        (429, "unavailable", None, True, "rate_limit"),
        (434, None, None, True, "provider_capacity"),
        (400, None, None, False, "invalid_request"),
        (401, None, None, False, "credentials"),
        (403, None, None, False, "credentials"),
        (500, None, None, True, "provider_server"),
    ],
)
def test_provider_errors_keep_status_and_retry_after(
    status, header, expected_delay, retryable, failure_kind
):
    headers = {"Retry-After": header} if header is not None else {}
    search = TavilySearch(
        "test-token",
        1,
        httpx.MockTransport(
            lambda _: httpx.Response(status, headers=headers, json={"detail": "sensitive detail"})
        ),
    )

    with pytest.raises(AIError) as failure:
        search.search_one("sample")

    error = failure.value
    assert error.code == "SEARCH_UNAVAILABLE"
    assert error.retryable is retryable
    assert error.status == status
    assert error.retry_after == expected_delay
    assert error.failure_kind == failure_kind
    assert "sensitive detail" not in str(error)


def test_timeout_is_a_retryable_single_request_failure():
    calls = []

    def respond(request):
        calls.append(request)
        raise httpx.ReadTimeout("simulated timeout", request=request)

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))

    with pytest.raises(AIError) as failure:
        search.search_one("sample")

    assert len(calls) == 1
    assert failure.value.retryable is True
    assert failure.value.status is None
