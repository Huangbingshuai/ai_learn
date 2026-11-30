from datetime import UTC, datetime

from sqlalchemy import select

from app.api import knowledge
from app.api.dependencies import digest
from app.db import (
    DocumentProcessingJob,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    SessionRow,
    User,
    new_id,
)
from app.services.knowledge_document_images import new_knowledge_image_key


def test_upload_uses_the_original_file_name(client, login, settings, tmp_path):
    settings.document_storage_dir = tmp_path / "private-documents"
    response = client.post(
        "/v1/knowledge-documents",
        headers=login(),
        data={"original_filename": "中国茶叶加工与风味.txt"},
        files={"file": ("temporary-8c12a.txt", "茶叶加工内容".encode(), "text/plain")},
    )

    assert response.status_code == 202, response.text
    assert response.json()["filename"] == "中国茶叶加工与风味.txt"


def test_last_preview_remains_readable_while_existing_document_is_reindexed(
    client, login, settings, database, tmp_path
):
    settings.document_storage_dir = tmp_path / "private-documents"
    headers = login()
    uploaded = client.post(
        "/v1/knowledge-documents",
        headers=headers,
        files={"file": ("lesson.md", b"First version", "text/markdown")},
    )
    assert uploaded.status_code == 202, uploaded.text
    document_id = uploaded.json()["documentId"]
    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        document.status = "QUEUED"
        document.extracted_text = "Previously extracted preview remains available."
        session.commit()

    response = client.get(f"/v1/knowledge-documents/{document_id}/content", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["content"] == "Previously extracted preview remains available."


def test_image_analysis_stage_progress_is_reported_as_a_distinct_processing_phase():
    now = datetime.now(UTC)
    document = KnowledgeDocument(
        id=new_id(),
        user_id=new_id(),
        filename="lesson.pdf",
        media_type="application/pdf",
        size_bytes=100,
        storage_key="documents/lesson.pdf",
        status="EXTRACTING",
        created_at=now,
        updated_at=now,
    )
    job = DocumentProcessingJob(
        id=new_id(),
        document_id=document.id,
        user_id=document.user_id,
        status="RUNNING",
        stage="ANALYZING_IMAGES",
        processed_units=1,
        total_units=4,
        attempt_count=1,
        created_at=now,
        updated_at=now,
    )

    view = knowledge._view(document, job)

    assert view.stage == "ANALYZING_IMAGES"
    assert view.progress == 23
    assert view.processedUnits == 1
    assert view.totalUnits == 4


def test_document_image_metadata_is_scoped_and_detached_for_cleanup(database):
    now = datetime.now(UTC)
    user_id, first_document_id, second_document_id = new_id(), new_id(), new_id()
    with database() as session:
        session.add(User(id=user_id, app_id="test-app", openid="image-metadata-user"))
        session.flush()
        first_document = KnowledgeDocument(
            id=first_document_id,
            user_id=user_id,
            filename="lesson.md",
            media_type="text/markdown",
            size_bytes=64,
            storage_key="documents/lesson-1.upload",
            status="READY",
            extracted_text="Original lesson text remains unchanged.",
            created_at=now,
            updated_at=now,
        )
        second_document = KnowledgeDocument(
            id=second_document_id,
            user_id=user_id,
            filename="other.txt",
            media_type="text/plain",
            size_bytes=32,
            storage_key="documents/lesson-2.upload",
            status="READY",
            extracted_text="Keep this document.",
            created_at=now,
            updated_at=now,
        )
        session.add_all(
            [
                first_document,
                second_document,
                KnowledgeDocumentImage(
                    id=new_id(),
                    document_id=first_document_id,
                    user_id=user_id,
                    source_reference="images/map.png",
                    original_filename="map.png",
                    object_key="knowledge-document-images/user/document/map.png",
                    media_type="image/png",
                    size_bytes=2048,
                    created_at=now,
                ),
            ]
        )
        session.commit()

        assert session.scalar(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.document_id == first_document_id
            )
        ).object_key == "knowledge-document-images/user/document/map.png"

        session.delete(first_document)
        session.commit()

        pending_cleanup = session.scalar(
            select(KnowledgeDocumentImage).where(
                KnowledgeDocumentImage.object_key
                == "knowledge-document-images/user/document/map.png"
            )
        )
        assert pending_cleanup is not None
        assert pending_cleanup.document_id is None
        assert pending_cleanup.object_key == "knowledge-document-images/user/document/map.png"
        preserved_document = session.get(KnowledgeDocument, second_document_id)
        assert preserved_document is not None
        assert preserved_document.extracted_text == "Keep this document."


def test_markdown_image_references_remain_plain_text_in_preview(
    client, login, database, settings, monkeypatch, tmp_path
):
    settings.document_storage_dir = tmp_path / "private-documents"
    headers = login()
    markdown = "# Geography\nA map follows.\n\n![Wetland map](./images/map.png)"
    document_response = client.post(
        "/v1/knowledge-documents",
        headers=headers,
        files={"file": ("lesson.md", markdown.encode(), "text/markdown")},
    )
    assert document_response.status_code == 202, document_response.text
    document_id = document_response.json()["documentId"]

    with database() as session:
        document = session.get(KnowledgeDocument, document_id)
        assert document is not None
        document.status = "READY"
        document.extracted_text = "[Geography]\nA map follows.\n\n![Wetland map](images/map.png)"
        session.flush()
        user_id = document.user_id
        session.add(
            KnowledgeDocumentImage(
                id=new_id(),
                document_id=document_id,
                user_id=user_id,
                source_reference="images/map.png",
                original_filename="map.png",
                object_key=new_knowledge_image_key(user_id, document_id, "png"),
                media_type="image/png",
                size_bytes=8,
                created_at=datetime.now(UTC),
            )
        )
        session.commit()

    sign_calls = []
    monkeypatch.setattr(knowledge, "sign_document_image", lambda *_args, **kwargs: sign_calls.append(kwargs))

    content_response = client.get(f"/v1/knowledge-documents/{document_id}/content", headers=headers)
    assert content_response.status_code == 200, content_response.text
    content = content_response.json()
    assert content["content"] == "[Geography]\nA map follows.\n\n![Wetland map](images/map.png)"
    assert len(content["blocks"]) == 1
    assert content["blocks"][0]["type"] == "text"
    assert content["blocks"][0]["text"] == content["content"]
    assert sign_calls == []


def test_other_users_cannot_read_content_or_trigger_image_signing(
    client, login, database, monkeypatch
):
    owner_headers = login()
    other_headers = login(device="device-another-owner")
    owner_token = owner_headers["Authorization"].removeprefix("Bearer ")
    now = datetime.now(UTC)
    with database() as session:
        user_id = session.scalar(
            select(SessionRow.user_id).where(SessionRow.token_digest == digest(owner_token))
        )
        document_id = new_id()
        session.add(
            KnowledgeDocument(
                id=document_id,
                user_id=user_id,
                filename="lesson.md",
                media_type="text/markdown",
                size_bytes=50,
                storage_key="documents/private-lesson.upload",
                status="READY",
                extracted_text="![Map](images/map.png)",
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            KnowledgeDocumentImage(
                id=new_id(),
                document_id=document_id,
                user_id=user_id,
                source_reference="images/map.png",
                original_filename="map.png",
                object_key=new_knowledge_image_key(user_id, document_id, "png"),
                media_type="image/png",
                size_bytes=8,
                created_at=now,
            )
        )
        session.commit()

    sign_calls = []
    monkeypatch.setattr(
        knowledge,
        "sign_document_image",
        lambda *_args, **kwargs: sign_calls.append(kwargs) or "https://private.example/image",
    )

    response = client.get(
        f"/v1/knowledge-documents/{document_id}/content", headers=other_headers
    )

    assert response.status_code == 404
    assert sign_calls == []
