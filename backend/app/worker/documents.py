"""Durable extraction and embedding worker for private knowledge documents."""

from datetime import timedelta

import httpx
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import (
    DocumentProcessingJob,
    KnowledgeChunk,
    KnowledgeDocument,
    new_id,
    utcnow,
)
from app.services.document_storage import LocalPrivateDocumentStorage
from app.services.knowledge_documents import (
    DocumentInputError,
    chunk_sections,
    extract_sections,
    preview,
    validate_docx_expanded_size,
    validate_extraction_quality,
    validate_pdf_page_count,
)
from app.services.mineru import extract_with_mineru
from app.worker.embeddings import embed_texts

EMBEDDING_BATCH_SIZE = 10
MAX_ATTEMPTS = 4


class DocumentProcessingWorker:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]):
        self.settings = settings
        self.sessions = sessions
        self.storage = LocalPrivateDocumentStorage(settings.document_storage_dir)
        self.lease_duration = timedelta(minutes=5)

    def process_once(self) -> bool:
        claim = self._claim()
        if claim is None:
            return False
        job_id, token = claim
        try:
            self._process(job_id, token)
        except DocumentInputError as error:
            self._fail(job_id, token, error.code, str(error), retryable=False)
        except Exception as error:  # noqa: BLE001 - isolate failures to the document job
            stage = self._stage(job_id)
            if stage == "EXTRACTING" and isinstance(error, httpx.HTTPError):
                code = "MINERU_REQUEST_FAILED"
            elif stage == "EMBEDDING" and isinstance(error, (httpx.HTTPError, ValueError)):
                code = "EMBEDDING_FAILED"
            else:
                code = "DOCUMENT_PROCESSING_FAILED"
            self._fail(job_id, token, code, "资料处理暂时失败，请重试。", retryable=True)
        return True

    def _stage(self, job_id: str) -> str | None:
        with self.sessions() as session:
            job = session.get(DocumentProcessingJob, job_id)
            return job.stage if job else None

    def _claim(self) -> tuple[str, str] | None:
        now = utcnow()
        with self.sessions.begin() as session:
            job = session.scalar(
                select(DocumentProcessingJob)
                .where(
                    or_(
                        (DocumentProcessingJob.status == "QUEUED")
                        & (DocumentProcessingJob.next_run_at <= now),
                        (DocumentProcessingJob.status == "RUNNING")
                        & (DocumentProcessingJob.lease_until <= now),
                        (DocumentProcessingJob.status == "RUNNING")
                        & (DocumentProcessingJob.lease_until.is_(None)),
                    )
                )
                .order_by(DocumentProcessingJob.next_run_at, DocumentProcessingJob.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.status = "RUNNING"
            job.attempt_count += 1
            job.lease_token = new_id()
            job.lease_until = now + self.lease_duration
            job.updated_at = now
            job_id, token = job.id, job.lease_token
            return job_id, token

    def _update(self, job_id: str, token: str, **values: object) -> tuple[str, str] | None:
        with self.sessions.begin() as session:
            job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return None
            document = session.get(KnowledgeDocument, job.document_id, with_for_update=True)
            if document is None:
                job.status = "FAILED"
                job.error_code = "DOCUMENT_DELETED"
                job.error_message = "资料已删除。"
                return None
            for name, value in values.items():
                if name.startswith("document__"):
                    setattr(document, name.removeprefix("document__"), value)
                else:
                    setattr(job, name, value)
            now = utcnow()
            job.lease_until = now + self.lease_duration
            job.updated_at = document.updated_at = now
            return (document.storage_key, document.filename)

    def _process(self, job_id: str, token: str) -> None:
        with self.sessions() as session:
            job = session.get(DocumentProcessingJob, job_id)
            document = session.get(KnowledgeDocument, job.document_id) if job else None
            resumable = bool(
                job
                and document
                and job.stage == "EMBEDDING"
                and document.status == "EMBEDDING"
                and session.scalar(
                    select(KnowledgeChunk.id)
                    .where(KnowledgeChunk.document_id == document.id)
                    .limit(1)
                )
            )
        if resumable:
            self._embed_pending(job_id, token, document.id)
            return

        storage_info = self._update(
            job_id,
            token,
            stage="EXTRACTING",
            processed_units=0,
            total_units=1,
            document__status="EXTRACTING",
        )
        if storage_info is None:
            return
        storage_key, filename = storage_info
        with self.storage.open(storage_key) as source:
            payload = source.read(self.settings.document_max_upload_bytes + 1)
        suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if suffix == "pdf":
            validate_pdf_page_count(payload, self.settings.document_max_pdf_pages)
        if suffix == "docx":
            validate_docx_expanded_size(
                payload, self.settings.document_max_extracted_chars
            )
        if suffix in {"pdf", "docx"}:
            identity = self._get_identity(job_id, token)
            if identity is None:
                return
            _, document_id = identity

            def report_extraction_progress(done: int, total: int) -> None:
                updated = self._update(
                    job_id,
                    token,
                    stage="EXTRACTING",
                    processed_units=max(0, done),
                    total_units=max(1, total),
                    document__status="EXTRACTING",
                )
                if updated is None:
                    raise RuntimeError("资料处理任务的执行权已失效。")

            sections = extract_with_mineru(
                self.settings,
                filename,
                payload,
                document_id=document_id,
                max_chars=self.settings.document_max_extracted_chars,
                progress=report_extraction_progress,
            )
        else:
            sections = extract_sections(
                filename, payload, max_chars=self.settings.document_max_extracted_chars
            )
        if not any(text.strip() for _, text in sections):
            if suffix == "pdf":
                message = (
                    "MinerU（含 OCR）未能从这份 PDF 提取出可用文字；页面可能为空，"
                    "或文件的字体/编码已损坏。请从原始文档重新导出后上传。"
                )
            elif suffix == "docx":
                message = "MinerU 未能从这份 DOCX 提取出可用文字，请确认文档正文存在后重新上传。"
            else:
                message = "没有从资料中提取到可用文字。"
            raise DocumentInputError(
                "NO_EXTRACTABLE_TEXT",
                message,
            )
        validate_extraction_quality(sections)
        extracted = preview(sections, self.settings.document_max_extracted_chars)
        self._update(
            job_id,
            token,
            stage="EXTRACTING",
            processed_units=1,
            total_units=1,
            document__extracted_text=extracted,
            document__status="CHUNKING",
        )
        chunks = chunk_sections(
            sections, self.settings.document_chunk_chars, self.settings.document_chunk_overlap_chars
        )
        if not chunks:
            raise DocumentInputError("NO_EXTRACTABLE_TEXT", "没有提取到可用文字。")
        owner_doc = self._get_identity(job_id, token)
        if owner_doc is None:
            return
        user_id, document_id = owner_doc
        self._update(
            job_id,
            token,
            stage="CHUNKING",
            processed_units=len(chunks),
            total_units=len(chunks),
            document__status="CHUNKING",
        )
        self._clear_chunks(document_id)
        with self.sessions.begin() as session:
            job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return
            session.add_all(
                [
                    KnowledgeChunk(
                        id=new_id(),
                        document_id=document_id,
                        user_id=user_id,
                        chunk_index=item.index,
                        content=item.content,
                        location=item.location,
                        embedding=None,
                    )
                    for item in chunks
                ]
            )
            job.stage = "EMBEDDING"
            job.processed_units = 0
            job.total_units = len(chunks)
            job.updated_at = utcnow()
            document = session.get(KnowledgeDocument, document_id, with_for_update=True)
            document.status = "EMBEDDING"
            document.updated_at = job.updated_at
        self._embed_pending(job_id, token, document_id)

    def _embed_pending(self, job_id: str, token: str, document_id: str) -> None:
        owner_doc = self._get_identity(job_id, token)
        if owner_doc is None:
            return
        user_id, _ = owner_doc
        while True:
            with self.sessions() as session:
                batch = session.scalars(
                    select(KnowledgeChunk)
                    .where(
                        KnowledgeChunk.document_id == document_id,
                        KnowledgeChunk.user_id == user_id,
                        KnowledgeChunk.embedding.is_(None),
                    )
                    .order_by(KnowledgeChunk.chunk_index)
                    .limit(EMBEDDING_BATCH_SIZE)
                ).all()
                content = [(item.id, item.content) for item in batch]
            if not content:
                break
            vectors = embed_texts(self.settings, [item[1] for item in content])
            with self.sessions.begin() as session:
                job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
                if job is None or job.status != "RUNNING" or job.lease_token != token:
                    return
                rows = [
                    session.get(KnowledgeChunk, item_id, with_for_update=True)
                    for item_id, _ in content
                ]
                for row, vector in zip(rows, vectors, strict=True):
                    row.embedding = vector
                job.processed_units = sum(
                    1
                    for _ in session.scalars(
                        select(KnowledgeChunk.id).where(
                            KnowledgeChunk.document_id == document_id,
                            KnowledgeChunk.embedding.is_not(None),
                        )
                    )
                )
                job.updated_at = utcnow()
        with self.sessions.begin() as session:
            job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return
            document = session.get(KnowledgeDocument, document_id, with_for_update=True)
            document.status = "READY"
            document.error_code = document.error_message = None
            document.updated_at = utcnow()
            job.status = "SUCCEEDED"
            job.stage = "READY"
            job.processed_units = job.total_units or 0
            job.error_code = job.error_message = None
            job.lease_token = job.lease_until = None
            job.updated_at = utcnow()

    def _get_identity(self, job_id: str, token: str) -> tuple[str, str] | None:
        with self.sessions() as session:
            job = session.get(DocumentProcessingJob, job_id)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return None
            return job.user_id, job.document_id

    def _clear_chunks(self, document_id: str) -> None:
        with self.sessions.begin() as session:
            session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))

    def _fail(self, job_id: str, token: str, code: str, message: str, *, retryable: bool) -> None:
        now = utcnow()
        with self.sessions.begin() as session:
            job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return
            document = session.get(KnowledgeDocument, job.document_id, with_for_update=True)
            if retryable and job.attempt_count < MAX_ATTEMPTS:
                job.status = "QUEUED"
                job.next_run_at = now + timedelta(
                    seconds=min(30 * 2 ** (job.attempt_count - 1), 900)
                )
            else:
                job.status = "FAILED"
                job.stage = "FAILED"
                if document is not None:
                    document.status = "FAILED"
            job.error_code = code
            job.error_message = message
            job.lease_token = job.lease_until = None
            job.updated_at = now
            if document is not None:
                document.error_code = code
                document.error_message = message
                document.updated_at = now
