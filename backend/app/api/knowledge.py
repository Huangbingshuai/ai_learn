"""Private document-library endpoints."""

import re
from datetime import datetime
from io import BytesIO
from pathlib import PurePath
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.api.dependencies import DB, CurrentUser
from app.api.errors import ApiError, ErrorView, not_found
from app.db import (
    DocumentProcessingJob,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    new_id,
    utcnow,
)
from app.services.document_storage import LocalPrivateDocumentStorage
from app.services.knowledge_document_images import sign_document_image
from app.services.knowledge_documents import (
    DocumentInputError,
    normalize_image_reference,
    validate_upload,
)

router = APIRouter(
    responses={
        401: {"model": ErrorView},
        404: {"model": ErrorView},
        413: {"model": ErrorView},
        422: {"model": ErrorView},
    }
)
_MARKDOWN_IMAGE_REFERENCE = re.compile(
    r"!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+[^)]*)?\s*\)"
)


class DocumentView(BaseModel):
    documentId: str
    filename: str
    mediaType: str
    sizeBytes: int
    status: Literal["QUEUED", "EXTRACTING", "CHUNKING", "EMBEDDING", "READY", "FAILED"]
    stage: str | None = None
    progress: int
    processedUnits: int
    totalUnits: int | None = None
    errorCode: str | None = None
    errorMessage: str | None = None
    createdAt: datetime
    updatedAt: datetime


class DocumentList(BaseModel):
    items: list[DocumentView]


class DocumentContent(BaseModel):
    documentId: str
    filename: str
    content: str
    blocks: list["DocumentContentBlock"]


class DocumentContentBlock(BaseModel):
    type: Literal["text", "image", "placeholder"]
    text: str | None = None
    url: str | None = None
    mimeType: str | None = None
    alt: str | None = None


class DocumentRename(BaseModel):
    filename: str


def _view(document: KnowledgeDocument, job: DocumentProcessingJob | None) -> DocumentView:
    if document.status == "READY":
        progress = 100
    elif job and job.total_units:
        stage_base = {
            "EXTRACTING": 5,
            "ANALYZING_IMAGES": 20,
            "CHUNKING": 35,
            "EMBEDDING": 40,
        }.get(job.stage, 0)
        stage_weight = {
            "EXTRACTING": 15,
            "ANALYZING_IMAGES": 15,
            "CHUNKING": 5,
            "EMBEDDING": 55,
        }.get(job.stage, 0)
        progress = min(95, stage_base + int(stage_weight * job.processed_units / job.total_units))
    else:
        progress = 0
    return DocumentView(
        documentId=document.id,
        filename=document.filename,
        mediaType=document.media_type,
        sizeBytes=document.size_bytes,
        status=document.status,
        stage=job.stage if job else None,
        progress=progress,
        processedUnits=job.processed_units if job else 0,
        totalUnits=job.total_units if job else None,
        errorCode=document.error_code or (job.error_code if job else None),
        errorMessage=document.error_message or (job.error_message if job else None),
        createdAt=document.created_at,
        updatedAt=document.updated_at,
    )


def _storage(request: Request) -> LocalPrivateDocumentStorage:
    return LocalPrivateDocumentStorage(request.app.state.settings.document_storage_dir)


def _owned(
    db: DB, user_id: str, document_id: UUID
) -> tuple[KnowledgeDocument, DocumentProcessingJob | None]:
    document = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == str(document_id), KnowledgeDocument.user_id == user_id
        )
    )
    if document is None:
        raise not_found()
    job = db.scalar(
        select(DocumentProcessingJob).where(DocumentProcessingJob.document_id == document.id)
    )
    return document, job


@router.post("/knowledge-documents", status_code=202)
async def upload_document(
    request: Request,
    db: DB,
    user_id: CurrentUser,
    file: Annotated[UploadFile, File()],
    original_filename: Annotated[str | None, Form()] = None,
) -> DocumentView:
    settings = request.app.state.settings
    payload = await file.read(settings.document_max_upload_bytes + 1)
    selected_filename = request.query_params.get("original_filename") or original_filename or file.filename or ""
    try:
        filename, media_type = validate_upload(
            selected_filename,
            file.content_type or "",
            payload,
            settings.document_max_upload_bytes,
        )
    except DocumentInputError as error:
        status = 413 if error.code == "DOCUMENT_TOO_LARGE" else 422
        raise ApiError(status, error.code, str(error)) from None
    storage = _storage(request)
    storage_key = storage.store(user_id, BytesIO(payload))
    now = utcnow()
    document = KnowledgeDocument(
        id=new_id(),
        user_id=user_id,
        filename=filename,
        media_type=media_type,
        size_bytes=len(payload),
        storage_key=storage_key,
        status="QUEUED",
        created_at=now,
        updated_at=now,
    )
    job = DocumentProcessingJob(
        id=new_id(),
        document_id=document.id,
        user_id=user_id,
        status="QUEUED",
        stage="QUEUED",
        processed_units=0,
        total_units=None,
        attempt_count=0,
        next_run_at=now,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(document)
        db.flush()
        db.add(job)
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(storage_key)
        raise
    return _view(document, job)


@router.get("/knowledge-documents")
def list_documents(db: DB, user_id: CurrentUser) -> DocumentList:
    rows = db.execute(
        select(KnowledgeDocument, DocumentProcessingJob)
        .outerjoin(DocumentProcessingJob, DocumentProcessingJob.document_id == KnowledgeDocument.id)
        .where(KnowledgeDocument.user_id == user_id)
        .order_by(KnowledgeDocument.created_at.desc())
        .limit(100)
    ).all()
    return DocumentList(items=[_view(document, job) for document, job in rows])


@router.get("/knowledge-documents/{document_id}")
def read_document(document_id: UUID, db: DB, user_id: CurrentUser) -> DocumentView:
    document, job = _owned(db, user_id, document_id)
    return _view(document, job)


@router.get("/knowledge-documents/{document_id}/content")
def read_content(
    request: Request, document_id: UUID, db: DB, user_id: CurrentUser
) -> DocumentContent:
    document, _ = _owned(db, user_id, document_id)
    # During a bounded reindex, keep the last successfully extracted preview readable.
    # New uploads have no extracted_text until the first parse completes.
    if not document.extracted_text:
        raise ApiError(409, "DOCUMENT_NOT_READY", "资料处理完成后即可查看内容。", True)
    if PurePath(document.filename).suffix.lower() in {".md", ".markdown", ".txt"}:
        return DocumentContent(
            documentId=document.id,
            filename=document.filename,
            content=document.extracted_text,
            blocks=[DocumentContentBlock(type="text", text=document.extracted_text)],
        )
    assets = db.scalars(
        select(KnowledgeDocumentImage).where(
            KnowledgeDocumentImage.document_id == document.id,
            KnowledgeDocumentImage.user_id == user_id,
        )
    ).all()
    request_settings = request.app.state.settings
    assets_by_reference = {asset.source_reference: asset for asset in assets}
    blocks: list[DocumentContentBlock] = []
    cursor = 0
    for match in _MARKDOWN_IMAGE_REFERENCE.finditer(document.extracted_text):
        if match.start() > cursor:
            blocks.append(DocumentContentBlock(type="text", text=document.extracted_text[cursor : match.start()]))
        alt = match.group(1).strip() or None
        source_reference = normalize_image_reference(match.group(2) or match.group(3) or "")
        image = assets_by_reference.get(source_reference) if source_reference else None
        signed_url = (
            sign_document_image(
                request_settings,
                user_id=user_id,
                document_id=document.id,
                object_key=image.object_key,
            )
            if image
            else None
        )
        if signed_url and image:
            blocks.append(
                DocumentContentBlock(
                    type="image", url=signed_url, mimeType=image.media_type, alt=alt
                )
            )
        else:
            blocks.append(DocumentContentBlock(type="placeholder", text="图片暂不可用。", alt=alt))
        cursor = match.end()
    if cursor < len(document.extracted_text):
        blocks.append(DocumentContentBlock(type="text", text=document.extracted_text[cursor:]))
    if not blocks:
        blocks.append(DocumentContentBlock(type="text", text=document.extracted_text))
    return DocumentContent(
        documentId=document.id,
        filename=document.filename,
        content=document.extracted_text,
        blocks=blocks,
    )


@router.patch("/knowledge-documents/{document_id}")
def rename_document(
    document_id: UUID, payload: DocumentRename, db: DB, user_id: CurrentUser
) -> DocumentView:
    document, job = _owned(db, user_id, document_id)
    filename = PurePath(payload.filename.replace("\\", "/")).name.strip()
    if not filename or len(filename) > 255:
        raise ApiError(422, "INVALID_DOCUMENT_NAME", "请输入有效的资料名称。")
    valid_suffixes = {
        "application/pdf": {".pdf"},
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
        "text/plain": {".txt"},
        "text/markdown": {".md", ".markdown"},
    }
    if PurePath(filename).suffix.lower() not in valid_suffixes.get(document.media_type, set()):
        raise ApiError(422, "INVALID_DOCUMENT_NAME", "资料名称的扩展名必须与文件类型一致。")
    document.filename = filename
    document.updated_at = utcnow()
    db.commit()
    return _view(document, job)


@router.post("/knowledge-documents/{document_id}/retry", status_code=202)
def retry_document(document_id: UUID, db: DB, user_id: CurrentUser) -> DocumentView:
    document, job = _owned(db, user_id, document_id)
    if document.status != "FAILED" or job is None:
        raise ApiError(409, "DOCUMENT_NOT_RETRYABLE", "当前资料无需重新处理。")
    now = utcnow()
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
    db.commit()
    return _view(document, job)


@router.delete("/knowledge-documents/{document_id}", status_code=204)
def delete_document(document_id: UUID, request: Request, db: DB, user_id: CurrentUser) -> Response:
    document, _ = _owned(db, user_id, document_id)
    _storage(request).delete(document.storage_key)
    db.execute(
        delete(KnowledgeDocument).where(
            KnowledgeDocument.id == document.id, KnowledgeDocument.user_id == user_id
        )
    )
    db.commit()
    return Response(status_code=204)
