"""Queue existing PDF/DOCX documents for the normal image-aware worker."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import DocumentProcessingJob, KnowledgeDocument, new_id, utcnow

SUPPORTED_MEDIA_TYPES = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def count_ready_documents(session: Session) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(KnowledgeDocument)
            .where(
                KnowledgeDocument.status == "READY",
                KnowledgeDocument.media_type.in_(SUPPORTED_MEDIA_TYPES),
            )
        )
        or 0
    )


def queue_ready_documents(session: Session, *, limit: int) -> int:
    """Atomically queue one bounded batch; repeated calls skip already queued work."""
    documents = session.scalars(
        select(KnowledgeDocument)
        .where(
            KnowledgeDocument.status == "READY",
            KnowledgeDocument.media_type.in_(SUPPORTED_MEDIA_TYPES),
        )
        .order_by(KnowledgeDocument.created_at, KnowledgeDocument.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    if not documents:
        return 0

    now = utcnow()
    jobs = {
        job.document_id: job
        for job in session.scalars(
            select(DocumentProcessingJob)
            .where(DocumentProcessingJob.document_id.in_([doc.id for doc in documents]))
            .with_for_update()
        ).all()
    }
    for document in documents:
        job = jobs.get(document.id)
        if job is None:
            job = DocumentProcessingJob(
                id=new_id(),
                document_id=document.id,
                user_id=document.user_id,
                status="QUEUED",
                stage="QUEUED",
                processed_units=0,
                total_units=None,
                attempt_count=0,
                next_run_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(job)
        else:
            job.status = "QUEUED"
            job.stage = "QUEUED"
            job.processed_units = 0
            job.total_units = None
            job.error_code = None
            job.error_message = None
            job.lease_token = None
            job.lease_until = None
            job.next_run_at = now
            job.updated_at = now
        document.status = "QUEUED"
        document.error_code = None
        document.error_message = None
        document.updated_at = now
    return len(documents)
