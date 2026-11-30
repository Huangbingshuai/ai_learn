from datetime import timedelta
from io import BytesIO

from docx import Document as DocxDocument
from pydantic import SecretStr
from pypdf import PdfWriter
from sqlalchemy import select

from app.db import (
    DocumentProcessingJob,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    KnowledgeDocumentImageCaption,
    User,
    new_id,
    utcnow,
)
from app.services.document_storage import LocalPrivateDocumentStorage
from app.services.mineru import MinerUExtraction, MinerUImage
from app.worker import documents as worker_module
from app.worker.documents import DocumentProcessingWorker
from app.worker.knowledge_retrieval import retrieve_document_chunks

PNG = b"\x89PNG\r\n\x1a\nminimal-png-payload"
EMBEDDING = [0.0] * 1024


def _pdf_bytes():
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(output)
    return output.getvalue()


def _docx_bytes():
    output = BytesIO()
    document = DocxDocument()
    document.add_paragraph("湿地水位变化影响周边植物分布。")
    document.save(output)
    return output.getvalue()


def _enqueue(database, settings, tmp_path, filename, payload):
    settings.document_storage_dir = tmp_path / "private-documents"
    user_id, document_id, job_id = new_id(), new_id(), new_id()
    storage = LocalPrivateDocumentStorage(settings.document_storage_dir)
    storage_key = storage.store(user_id, BytesIO(payload))
    now = utcnow()
    with database.begin() as session:
        session.add(User(id=user_id, app_id="test-app", openid=new_id()))
        session.flush()
        session.add(
            KnowledgeDocument(
                id=document_id,
                user_id=user_id,
                filename=filename,
                media_type=("application/pdf" if filename.endswith(".pdf") else "text/plain"),
                size_bytes=len(payload),
                storage_key=storage_key,
                status="QUEUED",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            DocumentProcessingJob(
                id=job_id,
                document_id=document_id,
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
        )
    return user_id, document_id, job_id


def _instant_embeddings(_settings, texts):
    return [EMBEDDING.copy() for _ in texts]


def test_pdf_image_caption_is_indexed_without_mutating_preview_or_private_image_assets(
    database, settings, tmp_path, monkeypatch
):
    settings = settings.model_copy(
        update={"dashscope_api_key": SecretStr("test-caption-key"), "document_storage_dir": tmp_path}
    )
    original = "河流在平原形成湿地。![湿地分布图](images/wetland.png)下游沉积物增加。"
    extraction = MinerUExtraction(
        sections=[("第 2 页", original)],
        images=[MinerUImage("images/wetland.png", "wetland.png", "image/png", PNG)],
    )
    user_id, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.pdf", _pdf_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "upload_document_image", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    caption_calls = []

    def describe(_settings, **kwargs):
        caption_calls.append(kwargs)
        return f"地图中湿地区域分布版本{len(caption_calls)}。"

    monkeypatch.setattr(worker_module, "caption_document_image", describe)
    worker = DocumentProcessingWorker(settings, database)

    worker._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        job = session.get(DocumentProcessingJob, job_id)
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
        image = session.scalar(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.document_id == document_id
            )
        )
        caption = session.scalar(
            select(KnowledgeDocumentImageCaption).where(
                KnowledgeDocumentImageCaption.document_id == document_id
            )
        )
        retrieved = retrieve_document_chunks(
            session,
            user_id=user_id,
            document_id=document_id,
            query="湿地区域分布",
            query_embedding=EMBEDDING,
        )

    assert document.status == "READY", (job.status, job.stage, job.error_code, job.error_message)
    assert original in document.extracted_text
    assert "地图中湿地区域分布在河流下游两侧" not in document.extracted_text
    assert any("地图中湿地区域分布版本1" in chunk.content for chunk in chunks)
    assert all(chunk.location == "第 2 页" for chunk in chunks)
    assert image is not None and image.source_reference == "images/wetland.png"
    assert caption is not None and caption.caption == "地图中湿地区域分布版本1。"
    assert caption.image_sha256
    assert any("地图中湿地区域分布" in item.content for item in retrieved)
    assert job.stage == "READY"
    assert len(caption_calls) == 1

    # A retry with identical extracted image bytes should reuse the grounded caption.
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    worker._process(job_id, token)
    assert len(caption_calls) == 1

    # Replacing extracted image content must refresh the caption and remove stale references.
    replacement = MinerUExtraction(
        sections=[("第 2 页", "新图表见此处。![水位图](images/level.png)")],
        images=[MinerUImage("images/level.png", "level.png", "image/png", PNG + b"updated")],
    )
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: replacement)
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    worker._process(job_id, token)
    assert len(caption_calls) == 2
    with database() as session:
        captions = session.scalars(
            select(KnowledgeDocumentImageCaption).where(
                KnowledgeDocumentImageCaption.document_id == document_id
            )
        ).all()
    assert len(captions) == 1
    assert captions[0].source_reference == "images/level.png"
    assert captions[0].image_sha256 != caption.image_sha256


def test_pdf_partial_caption_failure_keeps_text_and_successful_sibling_captions(
    database, settings, tmp_path, monkeypatch
):
    settings = settings.model_copy(update={"dashscope_api_key": SecretStr("test-caption-key")})
    original = "湿地地图 ![湿地图](images/wetland.png) 水位图 ![水位图](images/level.png) 正文继续。"
    extraction = MinerUExtraction(
        sections=[("正文", original)],
        images=[
            MinerUImage("images/wetland.png", "wetland.png", "image/png", PNG),
            MinerUImage("images/level.png", "level.png", "image/png", PNG + b"different"),
        ],
    )
    _, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.pdf", _pdf_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "upload_document_image", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)

    def describe(_settings, **kwargs):
        if kwargs["payload"] == PNG:
            raise RuntimeError("provider error with private payload")
        return "水位图显示河流水位逐月升高。"

    monkeypatch.setattr(worker_module, "caption_document_image", describe)
    worker = DocumentProcessingWorker(settings, database)
    worker._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
        captions = session.scalars(
            select(KnowledgeDocumentImageCaption).where(
                KnowledgeDocumentImageCaption.document_id == document_id
            )
        ).all()

    combined = " ".join(chunk.content for chunk in chunks)
    assert document.status == "READY", (document.status, [(item.content, item.location) for item in chunks])
    assert "正文继续" in document.extracted_text
    assert "图片：湿地图" in combined
    assert "水位图显示河流水位逐月升高" in combined
    assert len(captions) == 1 and captions[0].source_reference == "images/level.png"


def test_docx_images_are_captioned_and_added_to_retrieval_sections(
    database, settings, tmp_path, monkeypatch
):
    settings = settings.model_copy(update={"dashscope_api_key": SecretStr("test-caption-key")})
    original = "湿地水位变化影响周边植物分布。![水位变化图](media/figure1.png)"
    extraction = MinerUExtraction(
        sections=[("第 1 页", original)],
        images=[MinerUImage("media/figure1.png", "figure1.png", "image/png", PNG)],
    )
    _user_id, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.docx", _docx_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "upload_document_image", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    monkeypatch.setattr(
        worker_module,
        "caption_document_image",
        lambda *_args, **_kwargs: "图表显示水位在夏季达到峰值。",
    )

    DocumentProcessingWorker(settings, database)._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
        retrieved = retrieve_document_chunks(
            session,
            user_id=_user_id,
            document_id=document_id,
            query="夏季水位峰值",
            query_embedding=EMBEDDING,
        )
    assert document.status == "READY"
    assert original in document.extracted_text
    assert any("夏季达到峰值" in chunk.content for chunk in chunks)
    assert all(chunk.location == "第 1 页" for chunk in chunks)
    assert any(
        "夏季达到峰值" in match.content
        and match.document_name == "wetland.docx"
        and match.location == "第 1 页"
        for match in retrieved
    )


def test_markdown_and_txt_images_are_never_sent_to_caption_model(
    database, settings, tmp_path, monkeypatch
):
    payload = b"# Notes\n![Map](https://example.com/map.png)"
    settings = settings.model_copy(update={"dashscope_api_key": SecretStr("test-caption-key")})
    _, document_id, _ = _enqueue(database, settings, tmp_path, "notes.md", payload)
    with database.begin() as session:
        job = session.scalar(select(DocumentProcessingJob).where(DocumentProcessingJob.document_id == document_id))
        job.status, job.lease_token, job.lease_until = "RUNNING", new_id(), utcnow() + timedelta(minutes=5)
        token = job.lease_token
    calls = []

    def forbidden_caption(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("plain text formats must not trigger image analysis")

    monkeypatch.setattr(worker_module, "caption_document_image", forbidden_caption)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    worker = DocumentProcessingWorker(settings, database)
    worker._process(job.id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
    assert document.status == "READY"
    assert calls == []
    assert any("https://example.com/map.png" in chunk.content for chunk in chunks)


def test_unreferenced_pdf_images_do_not_trigger_caption_calls_or_block_text_indexing(
    database, settings, tmp_path, monkeypatch
):
    settings = settings.model_copy(update={"dashscope_api_key": SecretStr("test-caption-key")})
    extraction = MinerUExtraction(
        sections=[("正文", "湿地植物受季节性水位变化影响。")],
        images=[MinerUImage("images/orphan.png", "orphan.png", "image/png", PNG)],
    )
    _, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.pdf", _pdf_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "upload_document_image", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    calls = []
    monkeypatch.setattr(
        worker_module,
        "caption_document_image",
        lambda *_args, **_kwargs: calls.append(True),
    )

    DocumentProcessingWorker(settings, database)._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        job = session.scalar(
            select(DocumentProcessingJob).where(DocumentProcessingJob.id == job_id)
        )
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
    assert document.status == "READY"
    assert "湿地植物受季节性水位变化影响" in " ".join(chunk.content for chunk in chunks)
    assert calls == []
    assert job.stage == "READY"


def test_pdf_without_images_skips_caption_stage_and_completes_normally(
    database, settings, tmp_path, monkeypatch
):
    extraction = MinerUExtraction(sections=[("正文", "湿地生态系统具有季节变化。")], images=[])
    _, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.pdf", _pdf_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    worker = DocumentProcessingWorker(settings, database)

    worker._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        job = session.get(DocumentProcessingJob, job_id)
    assert document.status == "READY"
    assert job.stage == "READY"


def test_pdf_without_caption_configuration_keeps_original_text_indexable(
    database, settings, tmp_path, monkeypatch
):
    settings = settings.model_copy(update={"document_image_caption_enabled": False})
    original = "水位图显示湿地在夏季水位较高。![水位图](images/water.png)"
    extraction = MinerUExtraction(
        sections=[("第 1 页", original)],
        images=[MinerUImage("images/water.png", "water.png", "image/png", PNG)],
    )
    _, document_id, job_id = _enqueue(database, settings, tmp_path, "wetland.pdf", _pdf_bytes())
    token = new_id()
    with database.begin() as session:
        job = session.get(DocumentProcessingJob, job_id)
        job.status, job.lease_token, job.lease_until = "RUNNING", token, utcnow() + timedelta(minutes=5)
    monkeypatch.setattr(worker_module, "extract_with_mineru", lambda *_args, **_kwargs: extraction)
    monkeypatch.setattr(worker_module, "upload_document_image", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_module, "embed_texts", _instant_embeddings)
    calls = []
    monkeypatch.setattr(worker_module, "caption_document_image", lambda *_args, **_kwargs: calls.append(True))

    DocumentProcessingWorker(settings, database)._process(job_id, token)

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        job = session.get(DocumentProcessingJob, job_id)
        chunks = session.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
        ).all()
    assert document.status == "READY"
    assert job.stage == "READY"
    assert calls == []
    assert any("水位图显示湿地" in chunk.content for chunk in chunks)
