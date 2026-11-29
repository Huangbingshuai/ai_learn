from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import GenerationJob, KnowledgeDocument, RateLimit, User, utcnow
from app.main import create_app
from app.worker.queue import Worker


def submit(client, headers, topic, key):
    return client.post(
        "/v1/generation-jobs", json={"topic": topic}, headers={**headers, "Idempotency-Key": key}
    )


def test_generation_idempotency_binds_input_and_quota(client, database, login):
    headers = login()
    first = submit(client, headers, "　为什么会有 四季？", "topic")
    assert first.status_code == 202
    job = first.json()
    assert job["status"] == "QUEUED"
    assert job["topicTitle"] == "为什么会有 四季？"
    assert job["quizId"] is None
    same = submit(client, headers, "为什么会有四季", "topic")
    assert same.json() == job
    assert submit(client, headers, "月相变化", "topic").status_code == 409
    with database() as db:
        rows = db.scalars(select(GenerationJob)).all()
        assert len(rows) == 1
        assert rows[0].topic_version is None
        assert len(rows[0].input_digest) == 64
        assert [
            row.count
            for row in db.scalars(select(RateLimit).where(RateLimit.key.like("generation:%")))
        ] == [1, 1]
    assert client.get(f"/v1/generation-jobs/{job['jobId']}", headers=headers).json() == job
    assert (
        client.get(
            f"/v1/generation-jobs/{job['jobId']}", headers=login("other-123456789")
        ).status_code
        == 404
    )


def test_video_link_is_inferred_without_a_mode_flag_and_binds_idempotency(client, database, login):
    headers = login()
    request_headers = {**headers, "Idempotency-Key": "video-link"}
    submitted = client.post(
        "/v1/generation-jobs",
        json={
            "topic": "https://www.bilibili.com/video/BV1xx411c7mD?spm_id_from=share 学习地轴倾斜"
        },
        headers=request_headers,
    )
    assert submitted.status_code == 202, submitted.text
    view = submitted.json()
    assert view["source"] == "VIDEO"

    duplicate = client.post(
        "/v1/generation-jobs",
        json={"topic": "https://www.bilibili.com/video/BV1xx411c7mD 学习地轴倾斜"},
        headers=request_headers,
    )
    assert duplicate.status_code == 202
    assert duplicate.json() == view
    conflict = client.post(
        "/v1/generation-jobs",
        json={"topic": "https://www.bilibili.com/video/BV1xx411c7mD 学习地轴倾斜的原因"},
        headers=request_headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"

    with database() as session:
        row = session.get(GenerationJob, view["jobId"])
        assert row.source == "VIDEO"
        assert row.topic_input == "学习地轴倾斜"
        assert row.checkpoint["inputSource"] == "video_url"
        assert row.checkpoint["routeSource"] == "VIDEO"
        assert row.checkpoint["video"]["url"] == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_unsupported_video_platform_does_not_enqueue_as_topic(client, login, database):
    response = submit(client, login(), "https://v.qq.com/x/page/abc.html", "unsupported-video")
    assert response.status_code == 422
    assert response.json()["code"] == "VIDEO_PLATFORM_UNSUPPORTED"
    with database() as session:
        assert session.scalar(select(func.count()).select_from(GenerationJob)) == 0


def test_webpage_link_is_inferred_and_binds_canonical_url_and_scope(client, database, login):
    headers = {**login(), "Idempotency-Key": "webpage-link"}
    submitted = client.post(
        "/v1/generation-jobs",
        json={"topic": "https://Example.com/guide?utm_source=share#intro"},
        headers=headers,
    )
    assert submitted.status_code == 202, submitted.text
    view = submitted.json()
    assert view["source"] == "WEBPAGE"
    assert view["studyScope"] == "WHOLE_PAGE"

    duplicate = client.post(
        "/v1/generation-jobs",
        json={"topic": "https://example.com/guide"},
        headers=headers,
    )
    assert duplicate.status_code == 202
    assert duplicate.json() == view

    changed_scope = client.post(
        "/v1/generation-jobs",
        json={"topic": "请重点学习 https://example.com/guide"},
        headers=headers,
    )
    assert changed_scope.status_code == 409
    assert changed_scope.json()["code"] == "IDEMPOTENCY_CONFLICT"

    with database() as session:
        row = session.get(GenerationJob, view["jobId"])
        assert row.source == "WEBPAGE"
        assert row.topic_input is None
        assert row.checkpoint["inputSource"] == "webpage_url"
        assert row.checkpoint["routeSource"] == "WEBPAGE"
        assert row.checkpoint["webpage"] == {
            "url": "https://example.com/guide",
            "question": "",
            "studyScope": "WHOLE_PAGE",
        }


def test_webpage_learning_question_and_document_reference_precedence(client, login, database):
    headers = login()
    now = utcnow()
    with database.begin() as db:
        user_id = db.scalar(select(User.id))
        document = KnowledgeDocument(
            user_id=user_id,
            filename="资料.txt",
            media_type="text/plain",
            size_bytes=100,
            storage_key="test/webpage-precedence.txt",
            status="READY",
            extracted_text="资料正文",
            created_at=now,
            updated_at=now,
        )
        db.add(document)
        db.flush()
        document_id = document.id

    webpage = submit(
        client,
        headers,
        "学习页面中的缓存策略 https://example.com/guide",
        "webpage-focused",
    )
    assert webpage.status_code == 202, webpage.text
    webpage_view = webpage.json()
    assert webpage_view["source"] == "WEBPAGE"
    assert webpage_view["studyScope"] == "FOCUSED"
    with database() as session:
        row = session.get(GenerationJob, webpage_view["jobId"])
        assert row.topic_input == "学习页面中的缓存策略"
    with database.begin() as session:
        session.get(GenerationJob, webpage_view["jobId"]).status = "FAILED"

    rag = client.post(
        "/v1/generation-jobs",
        json={"topic": "https://example.com/guide", "documentId": document_id},
        headers={**headers, "Idempotency-Key": "webpage-document-precedence"},
    )
    assert rag.status_code == 202, rag.text
    assert rag.json()["source"] == "RAG"


@pytest.mark.parametrize(
    "topic, code",
    [
        ("", "INVALID_INPUT"),
        ("季", "INVALID_INPUT"),
        ("四" * 301, "INVALID_INPUT"),
        ("？ ！", "INVALID_INPUT"),
    ],
)
def test_invalid_topic_does_not_enqueue(client, login, database, topic, code):
    result = submit(client, login(), topic, "invalid")
    assert result.status_code == 422
    assert result.json()["code"] == code
    with database() as db:
        assert db.scalar(select(func.count()).select_from(GenerationJob)) == 0


def test_blank_question_with_ready_document_enqueues_rag_job(client, login, database):
    headers = login()
    now = utcnow()
    with database.begin() as db:
        user_id = db.scalar(select(User.id))
        document = KnowledgeDocument(
            user_id=user_id,
            filename="完整资料.txt",
            media_type="text/plain",
            size_bytes=100,
            storage_key="test/complete-material.txt",
            status="READY",
            extracted_text="资料正文",
            created_at=now,
            updated_at=now,
        )
        db.add(document)
        db.flush()
        document_id = document.id

    result = client.post(
        "/v1/generation-jobs",
        json={"topic": "  ", "documentId": document_id},
        headers={**headers, "Idempotency-Key": "blank-rag-question"},
    )

    assert result.status_code == 202, result.text
    duplicate = client.post(
        "/v1/generation-jobs",
        json={"documentId": document_id},
        headers={**headers, "Idempotency-Key": "blank-rag-question"},
    )
    assert duplicate.status_code == 202
    assert duplicate.json() == result.json()
    with database() as db:
        job = db.get(GenerationJob, result.json()["jobId"])
        assert job.source == "RAG"
        assert job.source_document_id == document_id
        assert job.topic_input is None
        assert job.checkpoint["ragDocumentId"] == document_id
    with database.begin() as db:
        job = db.get(GenerationJob, result.json()["jobId"])
        job.phase = "READING_SOURCES"
        job.checkpoint = {
            **job.checkpoint,
            "ragStudyScope": "WHOLE_DOCUMENT",
            "ragCoverageProgress": {"completedBatches": 2, "totalBatches": 5},
        }
    progress = client.get(f"/v1/generation-jobs/{result.json()['jobId']}", headers=headers).json()
    assert progress["studyScope"] == "WHOLE_DOCUMENT"
    assert progress["coverageProgress"] == {"completedBatches": 2, "totalBatches": 5}


def test_new_topic_enqueues_without_catalog_match(client, login, database):
    headers = login()
    job = submit(client, headers, "什么是 Vibe Coding？", "live")
    assert job.status_code == 202
    result = job.json()
    assert result["topicTitle"] == "什么是 Vibe Coding？"
    assert result["status"] == "QUEUED"
    assert result["createdAt"]
    assert submit(client, headers, "什么是 vibe-coding", "live").json() == result
    with database() as db:
        row = db.get(GenerationJob, result["jobId"])
        assert row.topic_key is None and row.topic_version is None


def test_graph_job_freezes_effective_model_policy_for_its_lifetime(
    client, login, database, settings
):
    first_settings = type(settings).model_validate(
        {
            **settings.model_dump(),
            "dashscope_api_key": "test-key",
            "quiz_stage_models": {
                "generation": {"provider": "qwen", "model": "qwen-test-a", "timeout": 45}
            },
        }
    )
    client.app.state.settings = first_settings
    headers = login()
    first_response = submit(client, headers, "四季变化", "policy-frozen")
    assert first_response.status_code == 202, first_response.text
    first = first_response.json()
    with database() as session:
        old = session.get(GenerationJob, first["jobId"])
        snapshot = old.model_policy
        assert snapshot["version"] == 1
        assert snapshot["stages"]["generation"]["model"] == "qwen-test-a"
        assert snapshot["stages"]["review"]["model"] == settings.qwen_model

    second_settings = type(settings).model_validate(
        {
            **first_settings.model_dump(),
            "quiz_stage_models": {
                "generation": {"provider": "qwen", "model": "qwen-test-b", "timeout": 45}
            },
        }
    )
    client.app.state.settings = second_settings
    with database.begin() as session:
        session.get(GenerationJob, first["jobId"]).status = "FAILED"
    second = submit(client, login("device-next-123"), "月相变化", "policy-next").json()
    with database() as session:
        assert session.get(GenerationJob, first["jobId"]).model_policy == snapshot
        assert (
            session.get(GenerationJob, second["jobId"]).model_policy["stages"]["generation"][
                "model"
            ]
            == "qwen-test-b"
        )


def test_builtin_like_topic_is_treated_as_user_input_and_only_one_job_runs(client, login, database):
    headers = login()
    first = submit(client, headers, "四季成因", "user-topic").json()
    assert first["topicTitle"] == "四季成因"
    assert submit(client, headers, "月相变化", "second-topic").status_code == 409
    with database() as db:
        rows = db.scalars(select(GenerationJob)).all()
        assert len(rows) == 1
        assert rows[0].topic_key is None


def test_home_can_restore_the_users_active_generation(client, login):
    headers = login()
    submitted = submit(client, headers, "一次函数", "restore-job").json()
    restored = client.get("/v1/generation-jobs/current", headers=headers)
    assert restored.status_code == 200
    assert restored.json()["jobId"] == submitted["jobId"]


def test_atomic_job_quota_and_concurrent_idempotency(database, settings):
    config = settings.model_copy(update={"user_daily_generation_limit": 1})
    with TestClient(create_app(config, database)) as client:
        token = client.post("/v1/dev/auth", json={"deviceId": "device-unique-123"}).json()[
            "accessToken"
        ]
        headers = {"Authorization": f"Bearer {token}"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(lambda _: submit(client, headers, "四季", "duplicate"), range(2))
            )
        assert [response.status_code for response in responses] == [202, 202]
        assert responses[0].json() == responses[1].json()
        assert submit(client, headers, "月相变化", "different").status_code == 409
        with database.begin() as db:
            first_job_id = db.scalar(select(GenerationJob.id))
            db.get(GenerationJob, first_job_id).status = "FAILED"
        assert submit(client, headers, "月相变化", "different").status_code == 429
    with database() as db:
        assert db.scalar(select(func.count()).select_from(GenerationJob)) == 1
        assert [
            row.count
            for row in db.scalars(select(RateLimit).where(RateLimit.key.like("generation:%")))
        ] == [1, 1]


def test_expired_generation_without_worker_has_terminal_projection(client, login, database):
    headers = login()
    job_id = submit(client, headers, "月相变化", "one").json()["jobId"]
    with database.begin() as db:
        db.get(GenerationJob, job_id).expires_at = utcnow() - timedelta(seconds=1)
    result = client.get(
        f"/v1/generation-jobs/{job_id}", headers={**headers, "X-Request-ID": "timeout"}
    )
    assert result.status_code == 200
    assert result.json()["status"] == "FAILED"
    assert result.json()["error"] == {
        "code": "PROVIDER_TIMEOUT",
        "message": "生成超时了，可以重新生成或换个主题。",
        "requestId": "timeout",
        "retryable": True,
    }


def test_large_request_is_rejected_without_logging_input(client, login):
    data = "x" * 34000
    result = client.post("/v1/generation-jobs", json={"topic": data}, headers=login())
    assert result.status_code == 413
    assert result.json()["code"] == "REQUEST_TOO_LARGE"
    assert data[0:20] not in result.text


def test_job_poll_returns_only_public_provider_failure(client, database, login):
    headers = login()
    job = submit(client, headers, "四季", "one").json()
    with database.begin() as db:
        row = db.get(GenerationJob, job["jobId"])
        row.status = "FAILED"
        row.phase = None
        row.error_code = "UNSUITABLE_CONTENT"
        row.error_message = "内容未通过检查。"
    result = client.get(f"/v1/generation-jobs/{job['jobId']}", headers=headers).json()
    assert result["status"] == "FAILED"
    assert result["quizId"] is None
    assert set(result["error"]) == {"code", "message", "requestId", "retryable"}
    assert not result["error"]["retryable"]


def test_private_review_diagnostics_survive_checkpoint_cleanup_and_expire(
    client, database, login, settings
):
    headers = login()
    job = submit(client, headers, "四季变化", "private-review-diagnostics").json()
    diagnostic = [
        {
            "round": 1,
            "findings": [
                {
                    "questionId": "q03",
                    "stem": "哪种情况成立？",
                    "optionId": "B",
                    "optionText": "选项内容",
                    "issueCode": "answer_mismatch",
                    "reason": "补充证据支持该选项，原答案与核验不一致。",
                    "evidenceIds": ["source-1"],
                    "disposition": "pending",
                }
            ],
        }
    ]
    with database.begin() as db:
        row = db.get(GenerationJob, job["jobId"])
        row.status = "FAILED"
        row.checkpoint = {"reviewResult": {"issues": ["private detail"]}}
        row.review_diagnostics = diagnostic
        from app.worker.queue import _clear_lease

        _clear_lease(row)

    with database() as db:
        row = db.get(GenerationJob, job["jobId"])
        assert row.checkpoint is None
        assert row.review_diagnostics == diagnostic
    public_job = client.get(f"/v1/generation-jobs/{job['jobId']}", headers=headers).json()
    assert "review_diagnostics" not in public_job
    assert "reviewDiagnostics" not in public_job
    assert "q03" not in str(public_job)

    with database.begin() as db:
        db.get(GenerationJob, job["jobId"]).created_at = utcnow() - timedelta(hours=49)
    Worker(settings, database, None).cleanup()
    with database() as db:
        assert db.get(GenerationJob, job["jobId"]) is None


def test_zero_daily_limits_allow_unlimited_generation(database, settings):
    config = settings.model_copy(
        update={"user_daily_generation_limit": 0, "global_daily_generation_limit": 0}
    )
    with TestClient(create_app(config, database)) as client:
        token = client.post("/v1/dev/auth", json={"deviceId": "unlimited-device"}).json()[
            "accessToken"
        ]
        headers = {"Authorization": f"Bearer {token}"}
        for index in range(12):
            response = submit(client, headers, f"自定义主题 {index}", f"unlimited-{index}")
            assert response.status_code == 202
            with database.begin() as db:
                db.get(GenerationJob, response.json()["jobId"]).status = "FAILED"
    with database() as db:
        assert db.scalar(select(func.count()).select_from(GenerationJob)) == 12
        assert (
            db.scalar(
                select(func.count())
                .select_from(RateLimit)
                .where(RateLimit.key.like("generation:%"))
            )
            == 0
        )
