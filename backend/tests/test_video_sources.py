import json
from contextlib import nullcontext

import httpx
import pytest

from app.worker import video_sources
from app.worker.ai import AIError
from app.worker.video_sources import classify_video_text, parse_caption


@pytest.mark.parametrize(
    ("text", "platform", "url", "question"),
    [
        (
            "https://b23.tv/abc?spm_id_from=share",
            "BILIBILI",
            "https://b23.tv/abc",
            "",
        ),
        (
            "请讲解 https://v.douyin.com/abc/ 如何看待这个实验？",
            "DOUYIN",
            "https://v.douyin.com/abc/",
            "请讲解 如何看待这个实验？",
        ),
        (
            "Loop Engineering全拆解 https://v.douyin.com/abc/ 复制此链接，打开Dou音搜索，直接观看视频！",
            "DOUYIN",
            "https://v.douyin.com/abc/",
            "Loop Engineering全拆解",
        ),
        (
            (
                "0.05 :9pm w@f.Bg 01/05 oDU:/ Loop Engineering详细视频内容和很长的分享标题 "
                "https://v.douyin.com/abc/ 复制此链接，打开Dou音搜索，直接观看视频！"
            ),
            "DOUYIN",
            "https://v.douyin.com/abc/",
            "",
        ),
    ],
)
def test_classify_video_link_and_strip_tracking(text, platform, url, question):
    assert classify_video_text(text) == (platform, url, question)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("https://www.bilibili.com.example.org/video/BV1xx", None),
        ("https://v.qq.com/x/page/abc.html", "VIDEO_PLATFORM_UNSUPPORTED"),
        ("ftp://www.bilibili.com/video/BV1xx", "VIDEO_INVALID_LINK"),
        (
            "https://www.bilibili.com/video/BV1xx https://v.douyin.com/abc",
            "VIDEO_INVALID_LINK",
        ),
    ],
)
def test_classify_rejects_unsupported_or_ambiguous_video_links(text, code):
    if code is None:
        assert classify_video_text(text) is None
        return
    with pytest.raises(AIError) as error:
        classify_video_text(text)
    assert error.value.code == code


def test_multiple_ordinary_webpage_urls_are_left_for_webpage_classifier():
    assert classify_video_text("https://example.com/a https://example.org/b") is None


def test_redirect_preflight_uses_public_browser_headers_without_proxy(monkeypatch):
    requested = {}

    class Client:
        def __init__(self, **kwargs):
            requested["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url, *, headers):
            requested["request"] = {**requested["client"]["headers"], **headers}
            return nullcontext(httpx.Response(200, request=httpx.Request(method, url)))

    monkeypatch.setattr(video_sources, "_resolve_public", lambda _host: None)
    monkeypatch.setattr(video_sources.httpx, "Client", Client)

    url = "https://www.bilibili.com/video/BV1example/"
    assert video_sources.resolve_video_redirects(url) == url
    assert requested["client"]["trust_env"] is False
    assert requested["request"]["User-Agent"].startswith("Mozilla/5.0")
    assert requested["request"]["Referer"] == "https://www.bilibili.com/"


def test_video_host_resolving_to_private_ip_is_rejected(monkeypatch):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("10.0.0.8", 0))],
    )

    with pytest.raises(AIError) as error:
        video_sources._resolve_public("www.bilibili.com")

    assert error.value.code == "VIDEO_INVALID_LINK"


def test_redirect_cannot_leave_the_platform_allowlist(monkeypatch):
    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url, *, headers):
            return nullcontext(
                httpx.Response(
                    302,
                    headers={"location": "https://evil.example/video"},
                    request=httpx.Request(method, url, headers=headers),
                )
            )

    monkeypatch.setattr(video_sources, "_resolve_public", lambda _host: None)
    monkeypatch.setattr(video_sources.httpx, "Client", Client)

    with pytest.raises(AIError) as error:
        video_sources.resolve_video_redirects("https://www.bilibili.com/video/BV1example")

    assert error.value.code == "VIDEO_INVALID_LINK"


def test_douyin_short_link_allows_iesdouyin_share_redirect(monkeypatch):
    responses = [
        (302, {"location": "https://www.iesdouyin.com/share/video/123456789/"}),
        (302, {"location": "https://www.douyin.com/video/123456789"}),
        (200, {}),
    ]

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method, url, *, headers):
            status, response_headers = responses.pop(0)
            return nullcontext(
                httpx.Response(
                    status,
                    headers=response_headers,
                    request=httpx.Request(method, url, headers=headers),
                )
            )

    monkeypatch.setattr(video_sources, "_resolve_douyin_host", lambda _host: None)
    monkeypatch.setattr(video_sources, "_resolve_public", lambda _host: None)
    monkeypatch.setattr(video_sources.httpx, "Client", Client)

    assert (
        video_sources.resolve_video_redirects("https://v.douyin.com/n5LMkUq6k9Q/")
        == "https://www.douyin.com/video/123456789"
    )


@pytest.mark.parametrize(
    ("address", "accepted"),
    [("198.18.0.239", True), ("10.0.0.8", False)],
)
def test_dashscope_result_dns_allows_only_public_or_clash_fake_ips(monkeypatch, address, accepted):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, (address, 0))],
    )

    if accepted:
        video_sources._resolve_dashscope_result_host(
            "dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
        )
    else:
        with pytest.raises(AIError) as error:
            video_sources._resolve_dashscope_result_host(
                "dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
            )
        assert error.value.code == "VIDEO_INVALID_LINK"


def test_dashscope_result_dns_accepts_unqualified_result_hostname(monkeypatch):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("198.18.0.239", 0))],
    )
    video_sources._resolve_dashscope_result_host("dashscope-result.oss-cn-beijing.aliyuncs.com")


def test_dashscope_result_dns_accepts_accelerated_result_hostname(monkeypatch):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("198.18.0.239", 0))],
    )
    video_sources._resolve_dashscope_result_host("dashscope-a717.oss-accelerate.aliyuncs.com")


def test_dashscope_result_dns_rejects_other_fake_ip_hostname(monkeypatch):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("198.18.0.239", 0))],
    )
    with pytest.raises(AIError) as error:
        video_sources._resolve_dashscope_result_host("evil.example")
    assert error.value.code == "VIDEO_INVALID_LINK"


@pytest.mark.parametrize(
    ("host", "address", "accepted"),
    [
        ("www.douyin.com", "198.18.0.241", True),
        ("v.douyin.com", "10.0.0.8", False),
        ("evil.example", "198.18.0.241", False),
    ],
)
def test_douyin_dns_allows_clash_fake_ips_only_for_supported_hosts(
    monkeypatch, host, address, accepted
):
    monkeypatch.setattr(
        video_sources.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, (address, 0))],
    )

    if accepted:
        video_sources._resolve_douyin_host(host)
    else:
        with pytest.raises(AIError) as error:
            video_sources._resolve_douyin_host(host)
        assert error.value.code == "VIDEO_INVALID_LINK"


def test_parse_vtt_and_srt_keep_timestamped_text():
    vtt = """WEBVTT

00:01.000 --> 00:03.500
你好，世界

00:00:04,000 --> 00:00:05,000
第二段 <b>重点</b>
"""
    assert parse_caption(vtt, "vtt") == [
        {"start": 1.0, "end": 3.5, "text": "你好，世界"},
        {"start": 4.0, "end": 5.0, "text": "第二段 重点"},
    ]


def test_parse_json3_subtitles_and_deduplicates_recent_repeats():
    source = json.dumps(
        {
            "events": [
                {"tStartMs": 1000, "dDurationMs": 500, "segs": [{"utf8": "字幕"}]},
                {"tStartMs": 2000, "dDurationMs": 500, "segs": [{"utf8": "字幕"}]},
                {"tStartMs": 3000, "dDurationMs": 500, "segs": [{"utf8": "新内容"}]},
            ]
        }
    )
    assert parse_caption(source, "json3") == [
        {"start": 1.0, "end": 1.5, "text": "字幕"},
        {"start": 3.0, "end": 3.5, "text": "新内容"},
    ]


def test_parse_douyin_router_data_reads_title_duration_and_play_url():
    payload = {
        "loaderData": {
            "video_(id)/page": {
                "aweme_detail": {
                    "desc": "河流会剪掉自己的弯",
                    "video": {
                        "duration": 23_500,
                        "play_addr": {
                            "url_list": ["https://video.example.net/public.mp4"],
                        },
                    },
                }
            }
        }
    }
    html = f"<script>window._ROUTER_DATA = {json.dumps(payload)};</script>".encode()
    parsed = video_sources._parse_douyin_router_data(html)
    assert parsed["title"] == "河流会剪掉自己的弯"
    assert parsed["duration"] == 23.5
    assert parsed["_douyin_video_url"] == "https://video.example.net/public.mp4"
    assert parsed["subtitles"] == {}


def test_parse_douyin_iteminfo_normalizes_playwm_url_and_duration():
    payload = {
        "status_code": 0,
        "item_list": [
            {
                "aweme_id": "123456789",
                "desc": "公开视频标题",
                "video": {
                    "duration": 23_500,
                    "play_addr": {
                        "url_list": [
                            "https://video.example.net/playwm/path/video.mp4?signature=keep"
                        ]
                    },
                },
            }
        ],
    }
    parsed = video_sources._parse_douyin_iteminfo(json.dumps(payload).encode())
    assert parsed is not None
    assert parsed["title"] == "公开视频标题"
    assert parsed["duration"] == 23.5
    assert parsed["_douyin_video_url"] == (
        "https://video.example.net/play/path/video.mp4?signature=keep"
    )


def test_parse_douyin_iteminfo_falls_back_on_encrypted_response():
    response = json.dumps(
        {"status_code": 11110, "status_msg": "encrypt_data_miss"}
    ).encode()
    assert video_sources._parse_douyin_iteminfo(response) is None


def test_douyin_uses_iteminfo_before_share_page(monkeypatch):
    calls = []
    payload = {
        "status_code": 0,
        "item_list": [
            {
                "aweme_id": "123456789",
                "desc": "API 标题",
                "video": {
                    "duration": 10_000,
                    "play_addr": {
                        "url_list": ["https://video.example.net/playwm/video.mp4"]
                    },
                },
            }
        ],
    }

    def fetch(url, *, headers, limit):
        calls.append((url, headers, limit))
        return json.dumps(payload).encode()

    monkeypatch.setattr(video_sources, "_fetch_douyin_bytes", fetch)
    metadata = video_sources._extract_douyin_public_video(
        "https://www.douyin.com/video/123456789",
        audio=False,
        max_duration_seconds=100,
        max_audio_bytes=1_000_000,
    )

    assert len(calls) == 1
    assert "aweme/iteminfo/" in calls[0][0]
    assert "item_ids=123456789" in calls[0][0]
    assert "Cookie" not in calls[0][1]
    assert metadata["title"] == "API 标题"
    assert metadata["_douyin_video_url"] == "https://video.example.net/play/video.mp4"


def test_douyin_iteminfo_failure_falls_back_to_share_page(monkeypatch):
    calls = []
    payload = {
        "loaderData": {
            "video_(id)/page": {
                "aweme_detail": {
                    "desc": "分享页标题",
                    "video": {
                        "duration": 12_000,
                        "play_addr": {
                            "url_list": ["https://video.example.net/playwm/video.mp4"]
                        },
                    },
                }
            }
        }
    }

    def fetch(url, *, headers, limit):
        calls.append(url)
        if "aweme/iteminfo/" in url:
            return json.dumps({"status_code": 11110}).encode()
        return f"<script>window._ROUTER_DATA = {json.dumps(payload)};</script>".encode()

    monkeypatch.setattr(video_sources, "_fetch_douyin_bytes", fetch)
    metadata = video_sources._extract_douyin_public_video(
        "https://www.douyin.com/video/123456789",
        audio=False,
        max_duration_seconds=100,
        max_audio_bytes=1_000_000,
    )

    assert len(calls) == 2
    assert "aweme/iteminfo/" in calls[0]
    assert "/share/video/123456789/" in calls[1]
    assert metadata["title"] == "分享页标题"
    assert metadata["_douyin_video_url"] == "https://video.example.net/play/video.mp4"


def test_douyin_does_not_fall_back_to_ytdlp(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise AIError("VIDEO_UNAVAILABLE", "需要平台验证。", False)

    monkeypatch.setattr(video_sources, "_extract_douyin_public_video", unavailable)
    with pytest.raises(AIError) as error:
        video_sources.extract_public_video("https://www.douyin.com/video/123456789")
    assert error.value.code == "VIDEO_UNAVAILABLE"


def test_alapi_submission_uses_token_body_and_share_url_payload(monkeypatch):
    requested = {}
    payload = {
        "code": 200,
        "success": True,
        "data": {"task_id": "task-123", "status": "processing", "duration": "12"},
    }

    class Client:
        def __init__(self, **kwargs):
            requested["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, *, json):
            requested["url"] = url
            requested["body"] = json
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(video_sources.httpx, "Client", Client)

    result = video_sources.submit_alapi_video_transcript(
        "https://v.douyin.com/abc123/", "test-token"
    )

    assert requested["url"] == "https://v3.alapi.cn/api/videoasr/submit"
    assert requested["body"] == {"token": "test-token", "url": "https://v.douyin.com/abc123/"}
    assert "token" not in requested["client"]["headers"]
    assert "Cookie" not in requested["client"]["headers"]
    assert result["task_id"] == "task-123"
    assert result["status"] == "processing"


def test_alapi_query_uses_task_id_and_normalizes_millisecond_sentences(monkeypatch):
    requested = {}
    payload = {
        "code": 200,
        "data": {
            "task_id": "task-123",
            "status": "success",
            "duration": "12",
            "text": "地球围绕太阳公转。",
            "sentences": '[{"begin_time":"1250","end_time":"3200","text":"地球围绕太阳公转。"}]',
        },
    }

    class Client:
        def __init__(self, **kwargs):
            requested["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, *, json):
            requested["url"] = url
            requested["body"] = json
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(video_sources.httpx, "Client", Client)
    result = video_sources.poll_alapi_video_transcript("task-123", "test-token")
    segments = video_sources.alapi_transcript_segments(result)

    assert requested["url"] == "https://v3.alapi.cn/api/videoasr/query"
    assert requested["body"] == {"token": "test-token", "task_id": "task-123"}
    assert segments == [{"start": 1.25, "end": 3.2, "text": "地球围绕太阳公转。"}]


def test_alapi_rejects_insufficient_credits_without_anonymous_fallback(monkeypatch):
    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, *, json):
            return httpx.Response(
                200,
                json={"code": 10005, "success": False, "message": "余额不足"},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(video_sources.httpx, "Client", Client)
    monkeypatch.setattr(
        video_sources,
        "_extract_douyin_public_video",
        lambda *_args, **_kwargs: pytest.fail("must not silently bypass ALAPI billing errors"),
    )

    with pytest.raises(AIError) as error:
        video_sources.submit_alapi_video_transcript("https://v.douyin.com/abc123/", "test-token")
    assert error.value.code == "VIDEO_PARSER_CONFIGURATION"


@pytest.mark.parametrize(
    "html",
    [
        b"<html>Sign in to continue</html>",
        b"<script>window._ROUTER_DATA = {bad json};</script>",
        b'<script>window._ROUTER_DATA = {"loaderData": {}};</script>',
    ],
)
def test_parse_douyin_router_data_rejects_login_shell_or_missing_video(html):
    with pytest.raises(AIError) as error:
        video_sources._parse_douyin_router_data(html)
    assert error.value.code == "VIDEO_UNAVAILABLE"


def test_douyin_video_id_accepts_public_video_and_share_urls():
    assert video_sources._douyin_aweme_id("https://www.douyin.com/video/123456789") == "123456789"
    assert video_sources._douyin_aweme_id("https://v.douyin.com/video/123456789/") == "123456789"
