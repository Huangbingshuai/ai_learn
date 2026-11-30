from sqlalchemy import select

from app.db import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    User,
    new_id,
    utcnow,
)
from app.services.knowledge_document_images import new_knowledge_image_key
from app.services.mineru import MinerUImage
from app.worker import documents as worker_module
from app.worker.documents import DocumentProcessingWorker


def test_deleted_document_image_cleanup_retries_until_object_is_removed(
    database, settings, monkeypatch
):
    now = utcnow()
    user_id, document_id = new_id(), new_id()
    object_key = new_knowledge_image_key(user_id, document_id, "png")
    with database() as session:
        session.add(User(id=user_id, app_id="test-app", openid="cleanup-retry-user"))
        session.flush()
        document = KnowledgeDocument(
            id=document_id,
            user_id=user_id,
            filename="lesson.md",
            media_type="text/markdown",
            size_bytes=32,
            storage_key="documents/cleanup-retry.upload",
            status="READY",
            extracted_text="Keep original text.",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        session.add(
            KnowledgeDocumentImage(
                id=new_id(),
                document_id=document_id,
                user_id=user_id,
                source_reference="images/map.png",
                original_filename="map.png",
                object_key=object_key,
                media_type="image/png",
                size_bytes=8,
                created_at=now,
            )
        )
        session.commit()
        session.delete(document)
        session.commit()

    delete_results = iter([False, True])
    deleted_keys = []

    def delete_image(_settings, **kwargs):
        deleted_keys.append(kwargs["object_key"])
        return next(delete_results)

    monkeypatch.setattr(worker_module, "delete_document_image", delete_image)
    worker = DocumentProcessingWorker(settings, database)

    assert not worker.cleanup_image_assets()
    with database() as session:
        pending = session.scalar(
            select(KnowledgeDocumentImage).where(KnowledgeDocumentImage.object_key == object_key)
        )
        assert pending is not None and pending.document_id is None

    assert worker.cleanup_image_assets()
    with database() as session:
        assert session.scalar(
            select(KnowledgeDocumentImage.id).where(KnowledgeDocumentImage.object_key == object_key)
        ) is None
    assert deleted_keys == [object_key, object_key]


def test_mineru_image_storage_failure_keeps_document_text_and_rag_chunks(
    database, settings, monkeypatch
):
    now = utcnow()
    user_id, document_id = new_id(), new_id()
    extracted_text = "[Geography]\nRivers shape the surrounding landscape."
    with database() as session:
        session.add(User(id=user_id, app_id="test-app", openid="image-soft-failure-user"))
        session.flush()
        session.add(
            KnowledgeDocument(
                id=document_id,
                user_id=user_id,
                filename="geography.pdf",
                media_type="application/pdf",
                size_bytes=128,
                storage_key="documents/geography.upload",
                status="CHUNKING",
                extracted_text=extracted_text,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            KnowledgeChunk(
                id=new_id(),
                document_id=document_id,
                user_id=user_id,
                chunk_index=0,
                content="Rivers shape the surrounding landscape.",
                location="Geography",
                embedding=[0.0] * 1024,
            )
        )
        session.commit()

    def upload_one(_settings, **kwargs):
        if kwargs["body"] == b"broken-oss-write":
            raise OSError("temporary OSS write failure")

    monkeypatch.setattr(worker_module, "upload_document_image", upload_one)
    worker = DocumentProcessingWorker(settings, database)
    worker._store_image_assets(
        user_id,
        document_id,
        [
            MinerUImage("images/fail.png", "fail.png", "image/png", b"broken-oss-write"),
            MinerUImage("images/keep.png", "keep.png", "image/png", b"stored-image"),
        ],
    )

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        chunk = session.scalar(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        )
        images = session.scalars(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.document_id == document_id
            )
        ).all()
        assert document is not None and document.extracted_text == extracted_text
        assert chunk is not None and chunk.content == "Rivers shape the surrounding landscape."
        assert [image.source_reference for image in images] == ["images/keep.png"]
