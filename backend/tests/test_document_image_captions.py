from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.services import document_image_captions as captions
from app.services.document_image_captions import ImageCaptionError, caption_document_image


def settings(**values):
    return Settings(
        _env_file=None,
        dashscope_api_key="test-secret",
        **values,
    )


def fake_response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def test_caption_client_sends_private_image_as_data_url_and_bounded_context(monkeypatch):
    observed = {}

    class Completions:
        def create(self, **kwargs):
            observed["request"] = kwargs
            return fake_response("河流上游的植被覆盖率较高。")

    class Client:
        def __init__(self, **kwargs):
            observed["client"] = kwargs
            self.chat = SimpleNamespace(completions=Completions())

        def close(self):
            observed["closed"] = True

    monkeypatch.setattr(captions, "OpenAI", Client)
    result = caption_document_image(
        settings(document_image_caption_max_context_chars=100),
        payload=b"fake image bytes",
        media_type="image/png",
        context="河流流域植被覆盖" * 20,
        location="第 3 页",
    )

    request = observed["request"]
    image_part = request["messages"][1]["content"][1]
    text_part = request["messages"][1]["content"][0]["text"]
    assert result == "河流上游的植被覆盖率较高。"
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")
    assert "第 3 页" in text_part
    assert "河流流域" in text_part
    assert len(text_part.split("附近的原文：", 1)[1].split("\n", 1)[0]) <= 100
    assert "test-secret" not in repr(request)
    assert observed["client"]["max_retries"] == 0
    assert observed["closed"]


def test_caption_client_sanitizes_provider_errors_and_does_not_log_payload(monkeypatch, caplog):
    class Completions:
        def create(self, **_kwargs):
            raise httpx.TimeoutException("secret test-secret and private image payload")

    class Client:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=Completions())

        def close(self):
            pass

    monkeypatch.setattr(captions, "OpenAI", Client)

    with pytest.raises(ImageCaptionError, match="图片描述服务调用失败") as error:
        caption_document_image(
            settings(), payload=b"private image payload", media_type="image/png", context="", location=""
        )

    assert "test-secret" not in str(error.value)
    assert "private image payload" not in caplog.text


@pytest.mark.parametrize("response_content", [None, "", " \n "])
def test_caption_client_rejects_empty_or_non_text_responses(monkeypatch, response_content):
    class Completions:
        def create(self, **_kwargs):
            return fake_response(response_content)

    class Client:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=Completions())

        def close(self):
            pass

    monkeypatch.setattr(captions, "OpenAI", Client)

    with pytest.raises(ImageCaptionError, match="空内容|无效内容"):
        caption_document_image(
            settings(), payload=b"image", media_type="image/png", context="", location=""
        )


def test_caption_is_disabled_without_credentials():
    with pytest.raises(ImageCaptionError, match="未配置"):
        caption_document_image(
            Settings(_env_file=None, dashscope_api_key=""),
            payload=b"image",
            media_type="image/png",
            context="",
            location="",
        )


def test_caption_response_is_normalized_and_bounded(monkeypatch):
    class Completions:
        def create(self, **_kwargs):
            return fake_response("  图表展示\n河流长度增长趋势。  " + "更多描述。" * 30)

    class Client:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=Completions())

        def close(self):
            pass

    monkeypatch.setattr(captions, "OpenAI", Client)
    result = caption_document_image(
        settings(document_image_caption_max_output_chars=100),
        payload=b"image",
        media_type="image/png",
        context="河流长度",
        location="第 2 页",
    )

    assert result.startswith("图表展示 河流长度增长趋势。")
    assert len(result) <= 100
