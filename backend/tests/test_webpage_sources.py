import pytest

from app.worker.ai import AIError
from app.worker.webpage_sources import classify_webpage_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "https://Example.com/guide?utm_source=share&chapter=2#section",
            ("https://example.com/guide?chapter=2", ""),
        ),
        (
            "请根据这个页面出题：https://example.com/guide?spm_id_from=share 重点考查第二章。",
            ("https://example.com/guide", "请根据这个页面出题 重点考查第二章"),
        ),
        ("https://例子.测试/路径", ("https://xn--fsqu00a.xn--0zwm56d/路径", "")),
    ],
)
def test_classify_and_canonicalize_webpage(text, expected):
    assert classify_webpage_text(text) == expected


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("https://example.com/a https://example.org/b", "WEBPAGE_MULTIPLE_LINKS"),
        ("https://", "WEBPAGE_INVALID_LINK"),
        ("ftp://example.com/page", "WEBPAGE_INVALID_LINK"),
        ("https://user:secret@example.com/page", "WEBPAGE_INVALID_LINK"),
        ("https://example.com:444/page", "WEBPAGE_INVALID_LINK"),
    ],
)
def test_reject_invalid_or_ambiguous_webpage_input(text, code):
    with pytest.raises(AIError) as error:
        classify_webpage_text(text)
    assert error.value.code == code


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("https://www.bilibili.com/video/BV1example", None),
        ("https://v.qq.com/x/page/abc.html", "VIDEO_PLATFORM_UNSUPPORTED"),
    ],
)
def test_video_urls_never_fall_through_to_webpage(text, code):
    if code is None:
        assert classify_webpage_text(text) is None
        return
    with pytest.raises(AIError) as error:
        classify_webpage_text(text)
    assert error.value.code == code
