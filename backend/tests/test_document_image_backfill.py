from datetime import UTC, datetime

from sqlalchemy import select

from app.db import (
    DocumentProcessingJob,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    User,
    new_id,
)
from app.services.document_image_backfill import count_ready_documents, queue_ready_documents


def test_backfill_counts_only_ready_pdf_docx_and_queues_bounded_batches(database):
    now = datetime.now(UTC)
    user_id = new_id()
    document_specs = [
        ("one.pdf", "application/pdf"),
        (
            "two.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("notes.md", "text/markdown"),
    ]
    ids = []
    with database.begin() as session:
        session.add(User(id=user_id, app_id="test-app", openid=new_id()))
        session.flush()
        for name, media_type in document_specs:
            document_id = new_id()
            ids.append(document_id)
            session.add(
                KnowledgeDocument(
                    id=document_id,
                    user_id=user_id,
                    filename=name,
                    media_type=media_type,
                    size_bytes=100,
                    storage_key=f"documents/{document_id}",
                    status="READY",
                    extracted_text="Existing preview stays stored.",
                    created_at=now,
                    updated_at=now,
                )
            )
        session.flush()
        for document_id in ids:
            session.add(
                DocumentProcessingJob(
                    id=new_id(),
                    document_id=document_id,
                    user_id=user_id,
                    status="SUCCEEDED",
                    stage="READY",
                    processed_units=1,
                    total_units=1,
                    attempt_count=1,
                    next_run_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.add(
            KnowledgeDocumentImage(
                id=new_id(),
                document_id=ids[0],
                user_id=user_id,
                source_reference="images/chart.png",
                original_filename="chart.png",
                object_key=f"knowledge-document-images/{user_id}/{ids[0]}/chart.png",
                media_type="image/png",
                size_bytes=2048,
                created_at=now,
            )
        )
        session.add(
            KnowledgeChunk(
                id=new_id(),
                document_id=ids[0],
                user_id=user_id,
                chunk_index=0,
                content="Existing indexed preview context.",
                location="第 1 页",
                embedding=[0.0] * 1024,
            )
        )

    with database.begin() as session:
        assert count_ready_documents(session) == 2
        assert queue_ready_documents(session, limit=1) == 1

    with database() as session:
        queued = session.scalars(
            select(KnowledgeDocument).where(KnowledgeDocument.status == "QUEUED")
        ).all()
        assert len(queued) == 1
        queued_document = queued[0]
        assert queued_document.extracted_text == "Existing preview stays stored."
        job = session.scalar(
            select(DocumentProcessingJob).where(
                DocumentProcessingJob.document_id == queued_document.id
            )
        )
        assert job.status == "QUEUED" and job.stage == "QUEUED"
        asset = session.scalar(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.document_id == queued_document.id
            )
        )
        if queued_document.id == ids[0]:
            assert asset is not None
            old_chunk = session.scalar(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id == ids[0])
            )
            assert old_chunk is not None and old_chunk.content == "Existing indexed preview context."

    with database.begin() as session:
        assert queue_ready_documents(session, limit=10) == 1
    with database.begin() as session:
        assert queue_ready_documents(session, limit=10) == 0
    with database() as session:
        assert session.scalar(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.document_id == ids[0],
                KnowledgeDocumentImage.object_key.endswith("chart.png"),
            )
        ) is not None
        assert session.scalar(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == ids[0])
        ).content == "Existing indexed preview context."
