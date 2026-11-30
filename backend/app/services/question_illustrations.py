"""Private OSS references and short-lived reads for question illustrations."""

from __future__ import annotations

import re

import oss2

from app.config import Settings

_OBJECT_KEY = re.compile(r"^question-illustrations/[0-9a-f-]{36}/[A-Za-z0-9_-]{1,64}\.png$")
URL_TTL_SECONDS = 60 * 60


def illustration_bucket(settings: Settings) -> oss2.Bucket | None:
    if not all(
        (
            settings.question_illustration_oss_endpoint,
            settings.question_illustration_oss_bucket,
            settings.question_illustration_oss_access_key_id.get_secret_value(),
            settings.question_illustration_oss_access_key_secret.get_secret_value(),
        )
    ):
        return None
    auth = oss2.Auth(
        settings.question_illustration_oss_access_key_id.get_secret_value(),
        settings.question_illustration_oss_access_key_secret.get_secret_value(),
    )
    return oss2.Bucket(
        auth,
        settings.question_illustration_oss_endpoint,
        settings.question_illustration_oss_bucket,
        is_cname=False,
        connect_timeout=10,
    )


def public_illustration(settings: Settings, reference: object) -> dict | None:
    """Resolve an internal snapshot reference to a display-only signed URL."""
    if not isinstance(reference, dict):
        return None
    object_key = reference.get("objectKey")
    if not isinstance(object_key, str) or not _OBJECT_KEY.fullmatch(object_key):
        return None
    bucket = illustration_bucket(settings)
    if bucket is None:
        return None
    try:
        url = bucket.sign_url("GET", object_key, expires=URL_TTL_SECONDS, slash_safe=False)
    except (oss2.exceptions.OssError, ValueError, TypeError):
        return None
    return {
        "url": url,
        "mimeType": "image/png",
        "width": reference.get("width"),
        "height": reference.get("height"),
    }
