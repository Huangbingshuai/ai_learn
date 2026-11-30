"""Private OSS storage helpers for images embedded in knowledge documents."""

from __future__ import annotations

import re
from uuid import UUID, uuid4

import oss2

from app.config import Settings

OBJECT_PREFIX = "knowledge-document-images/"
SIGNED_URL_TTL_SECONDS = 15 * 60
_OBJECT_KEY = re.compile(
    r"^knowledge-document-images/"
    r"(?P<user_id>[0-9a-f-]{36})/"
    r"(?P<document_id>[0-9a-f-]{36})/"
    r"(?P<asset_id>[0-9a-f]{32})\."
    r"(?P<extension>png|jpg|jpeg|gif|bmp|webp)$"
)


def knowledge_document_image_bucket(settings: Settings) -> oss2.Bucket | None:
    """Use the existing question-illustration bucket and credentials."""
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


def new_knowledge_image_key(user_id: str, document_id: str, extension: str) -> str:
    """Create a random object key that cannot enter the question image namespace."""
    owner_id = str(UUID(user_id))
    doc_id = str(UUID(document_id))
    normalized_extension = extension.lower().lstrip(".")
    if normalized_extension not in {"png", "jpg", "jpeg", "gif", "bmp", "webp"}:
        raise ValueError("Unsupported knowledge image extension.")
    return f"{OBJECT_PREFIX}{owner_id}/{doc_id}/{uuid4().hex}.{normalized_extension}"


def is_document_owned_image_key(object_key: object, user_id: str, document_id: str) -> bool:
    if not isinstance(object_key, str):
        return False
    match = _OBJECT_KEY.fullmatch(object_key)
    if match is None:
        return False
    try:
        return match.group("user_id") == str(UUID(user_id)) and match.group(
            "document_id"
        ) == str(UUID(document_id))
    except (ValueError, TypeError, AttributeError):
        return False


def document_id_for_image_key(object_key: object, user_id: str) -> str | None:
    """Recover the document namespace from a registered key for deletion retries."""
    if not isinstance(object_key, str):
        return None
    match = _OBJECT_KEY.fullmatch(object_key)
    if match is None:
        return None
    try:
        if match.group("user_id") != str(UUID(user_id)):
            return None
        return str(UUID(match.group("document_id")))
    except (ValueError, TypeError, AttributeError):
        return None


def upload_document_image(
    settings: Settings,
    *,
    user_id: str,
    document_id: str,
    object_key: str,
    body: bytes,
    media_type: str,
) -> None:
    """Upload a private image only under the owning document's generated namespace."""
    if not is_document_owned_image_key(object_key, user_id, document_id):
        raise ValueError("Invalid knowledge document image object key.")
    bucket = knowledge_document_image_bucket(settings)
    if bucket is None:
        raise RuntimeError("Knowledge document image storage is not configured.")
    bucket.put_object(
        object_key,
        body,
        headers={"Content-Type": media_type, "Cache-Control": "private, no-store"},
    )


def sign_document_image(
    settings: Settings, *, user_id: str, document_id: str, object_key: object
) -> str | None:
    """Sign a short-lived GET URL after checking both document ownership and namespace."""
    if not is_document_owned_image_key(object_key, user_id, document_id):
        return None
    bucket = knowledge_document_image_bucket(settings)
    if bucket is None:
        return None
    try:
        return bucket.sign_url("GET", object_key, expires=SIGNED_URL_TTL_SECONDS, slash_safe=False)
    except (oss2.exceptions.OssError, ValueError, TypeError):
        return None


def delete_document_image(
    settings: Settings, *, user_id: str, document_id: str, object_key: object
) -> bool:
    """Delete one registered object; refuse all keys outside this document's namespace."""
    if not is_document_owned_image_key(object_key, user_id, document_id):
        return False
    bucket = knowledge_document_image_bucket(settings)
    if bucket is None:
        return False
    try:
        bucket.delete_object(object_key)
    except oss2.exceptions.OssError:
        return False
    return True
