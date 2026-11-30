import pytest

from app.config import Settings


def test_image_caption_configuration_uses_dashscope_defaults_without_exposing_secrets():
    settings = Settings(
        _env_file=None,
        dashscope_api_key="existing-dashscope-key",
        document_image_caption_api_key="caption-only-key",
    )

    assert settings.document_image_caption_ready
    assert settings.effective_document_image_caption_api_key == "caption-only-key"
    assert settings.effective_document_image_caption_base_url == settings.dashscope_base_url
    assert settings.document_image_caption_model == "qwen3-vl-plus"
    assert "caption-only-key" not in repr(settings)


def test_image_caption_configuration_falls_back_to_existing_dashscope_key():
    settings = Settings(_env_file=None, dashscope_api_key="existing-dashscope-key")

    assert settings.document_image_caption_ready
    assert settings.effective_document_image_caption_api_key == "existing-dashscope-key"


def test_image_caption_is_disabled_without_caption_or_dashscope_key():
    settings = Settings(_env_file=None, dashscope_api_key="", document_image_caption_api_key="")

    assert not settings.document_image_caption_ready
    assert settings.effective_document_image_caption_api_key == ""


def test_image_caption_can_be_disabled_for_text_only_reindex_rollback():
    settings = Settings(
        _env_file=None,
        dashscope_api_key="existing-dashscope-key",
        document_image_caption_enabled=False,
    )

    assert not settings.document_image_caption_ready


def test_image_caption_base_url_requires_https():
    with pytest.raises(ValueError, match="DOCUMENT_IMAGE_CAPTION_BASE_URL must use HTTPS"):
        Settings(_env_file=None, document_image_caption_base_url="http://caption.example")


def test_image_caption_limits_are_validated():
    with pytest.raises(ValueError):
        Settings(_env_file=None, document_image_caption_max_images=0)
    with pytest.raises(ValueError):
        Settings(_env_file=None, document_image_caption_concurrency=5)
