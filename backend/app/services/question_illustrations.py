"""Private OSS references and short-lived reads for question illustrations."""

from __future__ import annotations

import re
from uuid import UUID

import oss2
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import KnowledgeDocument, KnowledgeDocumentImage
from app.services.knowledge_document_images import sign_document_image

_SOURCE_IMAGE_MEDIA_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/bmp",
    "image/webp",
}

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


def public_question_illustration(
    db: Session | None, settings: Settings, user_id: str | None, reference: object
) -> dict | None:
    """Resolve generated references as before and owner-scope RAG source images."""
    if not isinstance(reference, dict) or reference.get("kind") != "knowledge_document_image":
        return public_illustration(settings, reference)
    document_id = reference.get("documentId")
    source_reference = reference.get("sourceReference")
    if (
        db is None
        or not isinstance(user_id, str)
        or not isinstance(document_id, str)
        or not isinstance(source_reference, str)
    ):
        return None
    try:
        document_id = str(UUID(document_id))
        user_id = str(UUID(user_id))
    except ValueError:
        return None
    image = db.scalar(
        select(KnowledgeDocumentImage)
        .join(
            KnowledgeDocument,
            KnowledgeDocument.id == KnowledgeDocumentImage.document_id,
        )
        .where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.user_id == user_id,
            KnowledgeDocumentImage.document_id == document_id,
            KnowledgeDocumentImage.user_id == user_id,
            KnowledgeDocumentImage.source_reference == source_reference,
        )
    )
    if image is None or image.media_type not in _SOURCE_IMAGE_MEDIA_TYPES:
        return None
    url = sign_document_image(
        settings,
        user_id=user_id,
        document_id=document_id,
        object_key=image.object_key,
    )
    if url is None:
        return None
    location = reference.get("location")
    title = reference.get("sourceTitle")
    source_text = " · ".join(
        item.strip()
        for item in (title, location)
        if isinstance(item, str) and item.strip()
    )
    return {
        "url": url,
        "mimeType": image.media_type,
        "width": None,
        "height": None,
        "sourceText": source_text or None,
    }
