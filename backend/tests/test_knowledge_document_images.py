from uuid import uuid4

from app.services import knowledge_document_images as images


class _Bucket:
    def __init__(self):
        self.uploads = []
        self.signed = []
        self.deleted = []

    def put_object(self, key, body, headers):
        self.uploads.append((key, body, headers))

    def sign_url(self, method, key, expires, slash_safe):
        self.signed.append((method, key, expires, slash_safe))
        return f"https://private.example/{key}?signature=short-lived"

    def delete_object(self, key):
        self.deleted.append(key)


def test_knowledge_images_use_the_document_namespace_for_upload_sign_and_delete(
    monkeypatch, settings
):
    bucket = _Bucket()
    monkeypatch.setattr(images, "knowledge_document_image_bucket", lambda _settings: bucket)
    user_id, document_id = str(uuid4()), str(uuid4())
    object_key = images.new_knowledge_image_key(user_id, document_id, ".PNG")

    images.upload_document_image(
        settings,
        user_id=user_id,
        document_id=document_id,
        object_key=object_key,
        body=b"png-bytes",
        media_type="image/png",
    )
    signed_url = images.sign_document_image(
        settings, user_id=user_id, document_id=document_id, object_key=object_key
    )

    assert object_key.startswith("knowledge-document-images/")
    assert bucket.uploads == [
        (
            object_key,
            b"png-bytes",
            {"Content-Type": "image/png", "Cache-Control": "private, no-store"},
        )
    ]
    assert signed_url and "signature=short-lived" in signed_url
    assert bucket.signed == [("GET", object_key, images.SIGNED_URL_TTL_SECONDS, False)]
    assert images.delete_document_image(
        settings, user_id=user_id, document_id=document_id, object_key=object_key
    )
    assert bucket.deleted == [object_key]


def test_question_image_keys_and_other_document_keys_are_refused(monkeypatch, settings):
    bucket = _Bucket()
    monkeypatch.setattr(images, "knowledge_document_image_bucket", lambda _settings: bucket)
    user_id, document_id = str(uuid4()), str(uuid4())

    assert images.sign_document_image(
        settings,
        user_id=user_id,
        document_id=document_id,
        object_key=f"question-illustrations/{document_id}/question.png",
    ) is None
    assert not images.delete_document_image(
        settings,
        user_id=user_id,
        document_id=document_id,
        object_key=images.new_knowledge_image_key(str(uuid4()), document_id, "png"),
    )
    assert bucket.signed == []
    assert bucket.deleted == []
