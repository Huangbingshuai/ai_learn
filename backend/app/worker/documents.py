"""Durable extraction and embedding worker for private knowledge documents."""

import hashlib
import logging
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import timedelta
from threading import Lock

import httpx
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import (
    DocumentProcessingJob,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    KnowledgeDocumentImageCaption,
    new_id,
    utcnow,
)
from app.services.document_image_captions import caption_document_image
from app.services.document_storage import LocalPrivateDocumentStorage
from app.services.knowledge_document_images import (
    delete_document_image,
    document_id_for_image_key,
    new_knowledge_image_key,
    upload_document_image,
)
from app.services.knowledge_documents import (
    DocumentInputError,
    chunk_sections,
    extract_sections,
    preview,
    validate_docx_expanded_size,
    validate_extraction_quality,
    validate_pdf_page_count,
)
from app.services.knowledge_image_indexing import (
    enrich_sections_with_image_captions,
    find_image_occurrences,
)
from app.services.mineru import MinerUImage, extract_with_mineru
from app.worker.embeddings import embed_texts

EMBEDDING_BATCH_SIZE = 10
MAX_ATTEMPTS = 4
IMAGE_CLEANUP_INTERVAL_SECONDS = 60
IMAGE_CLEANUP_BATCH_SIZE = 50
logger = logging.getLogger(__name__)


class DocumentProcessingWorker:
    def __init__(self, settings: Settings, sessions: sessionmaker[Session]):
        self.settings = settings
        self.sessions = sessions
        self.storage = LocalPrivateDocumentStorage(settings.document_storage_dir)
        self.lease_duration = timedelta(minutes=5)
        self._next_image_cleanup_at = 0.0
        self._caption_rate_lock = Lock()
        self._caption_next_request_at = 0.0

    def process_once(self) -> bool:
        cleanup_ran = False
        if time.monotonic() >= self._next_image_cleanup_at:
            self._next_image_cleanup_at = time.monotonic() + IMAGE_CLEANUP_INTERVAL_SECONDS
            try:
                cleanup_ran = self.cleanup_image_assets()
            except Exception:
                logger.exception("Knowledge image cleanup pass failed")
        claim = self._claim()
        if claim is None:
            return cleanup_ran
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

    def cleanup_image_assets(self) -> bool:
        with self.sessions() as session:
            detached_assets = session.execute(
                select(
                    KnowledgeDocumentImage.id,
                    KnowledgeDocumentImage.user_id,
                    KnowledgeDocumentImage.object_key,
                )
                .where(KnowledgeDocumentImage.document_id.is_(None))
                .limit(IMAGE_CLEANUP_BATCH_SIZE)
            ).all()

        cleaned = False
        for asset_id, user_id, object_key in detached_assets:
            document_id = document_id_for_image_key(object_key, user_id)
            if document_id and delete_document_image(
                self.settings,
                user_id=user_id,
                document_id=document_id,
                object_key=object_key,
            ):
                with self.sessions.begin() as session:
                    asset = session.get(KnowledgeDocumentImage, asset_id)
                    if asset and asset.document_id is None:
                        session.delete(asset)
                        cleaned = True

        return cleaned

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
        image_assets: list[MinerUImage] = []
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

            extraction = extract_with_mineru(
                self.settings,
                filename,
                payload,
                document_id=document_id,
                max_chars=self.settings.document_max_extracted_chars,
                progress=report_extraction_progress,
            )
            sections = extraction.sections
            image_assets = extraction.images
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
        owner_doc = self._get_identity(job_id, token)
        if owner_doc is None:
            return
        user_id, document_id = owner_doc
        self._store_image_assets(user_id, document_id, image_assets)
        self._update(
            job_id,
            token,
            stage="EXTRACTING",
            processed_units=1,
            total_units=1,
            document__extracted_text=extracted,
            document__status="EXTRACTING",
        )
        retrieval_sections = sections
        if suffix in {"pdf", "docx"}:
            retrieval_sections = self._caption_images(
                job_id,
                token,
                user_id,
                document_id,
                sections,
                image_assets,
            )
        chunks = chunk_sections(
            retrieval_sections,
            self.settings.document_chunk_chars,
            self.settings.document_chunk_overlap_chars,
        )
        if not chunks:
            raise DocumentInputError("NO_EXTRACTABLE_TEXT", "没有提取到可用文字。")
        self._update(
            job_id,
            token,
            stage="CHUNKING",
            processed_units=0,
            total_units=len(chunks),
            document__status="CHUNKING",
        )
        with self.sessions.begin() as session:
            job = session.get(DocumentProcessingJob, job_id, with_for_update=True)
            if job is None or job.status != "RUNNING" or job.lease_token != token:
                return
            # Replace old chunks atomically with the enriched set. A failed batch
            # keeps the previous completed index available for a retry.
            session.execute(
                delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
            )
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

    def _caption_images(
        self,
        job_id: str,
        token: str,
        user_id: str,
        document_id: str,
        sections: list[tuple[str, str]],
        images: list[MinerUImage],
    ) -> list[tuple[str, str]]:
        if not images:
            self._clear_image_captions(document_id)
            return sections
        if not self.settings.document_image_caption_ready:
            self._clear_image_captions(document_id)
            logger.info("Image captioning disabled for document %s; indexing extracted text", document_id)
            return sections

        candidates = images[: self.settings.document_image_caption_max_images]
        if len(candidates) < len(images):
            logger.warning(
                "Image caption limit reached for document %s skipped_images=%s",
                document_id,
                len(images) - len(candidates),
            )
        references: list[str] = []
        occurrences_by_reference = {}
        for image in candidates:
            if image.source_reference in occurrences_by_reference:
                continue
            occurrences = find_image_occurrences(
                sections,
                image.source_reference,
                self.settings.document_image_caption_max_context_chars,
            )
            if not occurrences:
                logger.warning("Image reference has no matching section for document %s", document_id)
                continue
            references.append(image.source_reference)
            occurrences_by_reference[image.source_reference] = occurrences

        if not references:
            self._clear_image_captions(document_id)
            return sections

        self._set_caption_progress(job_id, token, 0, len(references))
        cached = self._load_image_captions(user_id, document_id, references)
        captions: dict[str, str] = {}
        pending: dict[Future[str], tuple[MinerUImage, str]] = {}
        completed = 0
        max_context = self.settings.document_image_caption_max_context_chars
        with ThreadPoolExecutor(
            max_workers=self.settings.document_image_caption_concurrency,
            thread_name_prefix="document-image-caption",
        ) as executor:
            for image in candidates:
                reference = image.source_reference
                if reference not in occurrences_by_reference:
                    continue
                digest = hashlib.sha256(image.payload).hexdigest()
                previous = cached.get(reference)
                if (
                    previous
                    and previous.image_sha256 == digest
                    and previous.model == self.settings.document_image_caption_model
                ):
                    captions[reference] = previous.caption
                    completed += 1
                    self._set_caption_progress(job_id, token, completed, len(references))
                    continue
                occurrence_context = "\n".join(
                    f"[{item.location}] {item.context}"
                    for item in occurrences_by_reference[reference]
                )[: max_context * 2]
                locations = ", ".join(
                    dict.fromkeys(item.location for item in occurrences_by_reference[reference])
                )[:200]
                future = executor.submit(
                    self._rate_limited_caption,
                    image.payload,
                    image.media_type,
                    occurrence_context,
                    locations,
                )
                pending[future] = (image, digest)

            while pending:
                done, _ = wait(pending, timeout=20, return_when=FIRST_COMPLETED)
                if not done:
                    self._set_caption_progress(job_id, token, completed, len(references))
                    continue
                for future in done:
                    image, digest = pending.pop(future)
                    try:
                        caption = future.result()
                        self._save_image_caption(
                            user_id, document_id, image.source_reference, digest, caption
                        )
                        captions[image.source_reference] = caption
                    except Exception as error:  # noqa: BLE001 - a single image never fails its document
                        self._delete_image_caption(document_id, image.source_reference)
                        logger.warning(
                            "Image caption failed for document %s image=%s exception_type=%s",
                            document_id,
                            image.filename[:100],
                            type(error).__name__,
                        )
                    completed += 1
                    self._set_caption_progress(job_id, token, completed, len(references))

        self._delete_stale_image_captions(document_id, references)
        return enrich_sections_with_image_captions(sections, captions)

    def _rate_limited_caption(
        self, payload: bytes, media_type: str, context: str, location: str
    ) -> str:
        spacing = 60 / self.settings.document_image_caption_requests_per_minute
        with self._caption_rate_lock:
            wait_seconds = self._caption_next_request_at - time.monotonic()
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            self._caption_next_request_at = time.monotonic() + spacing
        return caption_document_image(
            self.settings,
            payload=payload,
            media_type=media_type,
            context=context,
            location=location,
        )

    def _set_caption_progress(self, job_id: str, token: str, done: int, total: int) -> None:
        updated = self._update(
            job_id,
            token,
            stage="ANALYZING_IMAGES",
            processed_units=done,
            total_units=max(1, total),
            document__status="EXTRACTING",
        )
        if updated is None:
            raise RuntimeError("资料处理任务的执行权已失效。")

    def _load_image_captions(
        self, user_id: str, document_id: str, references: list[str]
    ) -> dict[str, KnowledgeDocumentImageCaption]:
        with self.sessions() as session:
            rows = session.scalars(
                select(KnowledgeDocumentImageCaption).where(
                    KnowledgeDocumentImageCaption.user_id == user_id,
                    KnowledgeDocumentImageCaption.document_id == document_id,
                    KnowledgeDocumentImageCaption.source_reference.in_(references),
                )
            ).all()
            return {row.source_reference: row for row in rows}

    def _save_image_caption(
        self,
        user_id: str,
        document_id: str,
        source_reference: str,
        image_sha256: str,
        caption: str,
    ) -> None:
        now = utcnow()
        with self.sessions.begin() as session:
            row = session.scalar(
                select(KnowledgeDocumentImageCaption)
                .where(
                    KnowledgeDocumentImageCaption.user_id == user_id,
                    KnowledgeDocumentImageCaption.document_id == document_id,
                    KnowledgeDocumentImageCaption.source_reference == source_reference,
                )
                .with_for_update()
            )
            if row is None:
                session.add(
                    KnowledgeDocumentImageCaption(
                        id=new_id(),
                        document_id=document_id,
                        user_id=user_id,
                        source_reference=source_reference,
                        image_sha256=image_sha256,
                        caption=caption,
                        model=self.settings.document_image_caption_model,
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                row.image_sha256 = image_sha256
                row.caption = caption
                row.model = self.settings.document_image_caption_model
                row.updated_at = now

    def _delete_image_caption(self, document_id: str, source_reference: str) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(KnowledgeDocumentImageCaption).where(
                    KnowledgeDocumentImageCaption.document_id == document_id,
                    KnowledgeDocumentImageCaption.source_reference == source_reference,
                )
            )

    def _clear_image_captions(self, document_id: str) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(KnowledgeDocumentImageCaption).where(
                    KnowledgeDocumentImageCaption.document_id == document_id
                )
            )

    def _delete_stale_image_captions(self, document_id: str, references: list[str]) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(KnowledgeDocumentImageCaption).where(
                    KnowledgeDocumentImageCaption.document_id == document_id,
                    KnowledgeDocumentImageCaption.source_reference.not_in(references),
                )
            )

    def _store_image_assets(
        self, user_id: str, document_id: str, images: list[MinerUImage]
    ) -> None:
        if not images:
            return
        with self.sessions() as session:
            existing = set(
                session.scalars(
                    select(KnowledgeDocumentImage.source_reference).where(
                        KnowledgeDocumentImage.document_id == document_id,
                        KnowledgeDocumentImage.user_id == user_id,
                    )
                ).all()
            )
        records: list[KnowledgeDocumentImage] = []
        uploaded_keys: list[str] = []
        for image in images:
            if image.source_reference in existing:
                continue
            object_key = new_knowledge_image_key(
                user_id, document_id, image.filename.rsplit(".", 1)[-1]
            )
            try:
                upload_document_image(
                    self.settings,
                    user_id=user_id,
                    document_id=document_id,
                    object_key=object_key,
                    body=image.payload,
                    media_type=image.media_type,
                )
            except Exception as error:  # noqa: BLE001 - preview image failures are non-fatal
                logger.warning(
                    "Unable to store one preview image for document %s exception_type=%s",
                    document_id,
                    type(error).__name__,
                )
                continue
            uploaded_keys.append(object_key)
            records.append(
                KnowledgeDocumentImage(
                    id=new_id(),
                    document_id=document_id,
                    user_id=user_id,
                    source_reference=image.source_reference,
                    original_filename=image.filename,
                    object_key=object_key,
                    media_type=image.media_type,
                    size_bytes=len(image.payload),
                    created_at=utcnow(),
                )
            )
        if not records:
            return
        try:
            with self.sessions.begin() as session:
                current_document_id = session.scalar(
                    select(KnowledgeDocument.id).where(
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.user_id == user_id,
                    )
                )
                if current_document_id is None:
                    raise RuntimeError("Knowledge document was deleted while storing images.")
                session.add_all(records)
        except Exception:
            for object_key in uploaded_keys:
                delete_document_image(
                    self.settings,
                    user_id=user_id,
                    document_id=document_id,
                    object_key=object_key,
                )
            logger.exception("Unable to persist images for document %s", document_id)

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
