import importlib
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import db
from app.domain.quizzes import MAX_WHOLE_DOCUMENT_QUESTIONS, RAG_RULES_VERSION, validate_quiz
from app.worker.ai import AIError
from tests.topic_fixtures import get_topic_version, load_fixed_quiz

DATA = Path(__file__).resolve().parent / "fixtures" / "topics"


@pytest.fixture
def worker_module():
    return importlib.import_module("app.worker.queue")


@pytest.fixture
def quiz():
    return json.loads((DATA / "fixed-seasons.json").read_text(encoding="utf-8"))


class FakeAI:
    model = "deepseek-flash"

    def __init__(self, *, quiz=None):
        self.quiz = quiz
        self.calls = []
        self.assessment = {"allowed": True, "reason": "NONE"}
        self.assessment_calls = 0
        self.verdicts = []
        self.generation = None
        self.summary = None

    def summarize(self, record):
        self.calls.append("summarize")
        return self.summary(record)

    def assess_quiz_request(self, _topic, _source):
        self.assessment_calls += 1
        if isinstance(self.assessment, Exception):
            raise self.assessment
        return self.assessment


def queue_generation(database, settings, **overrides):
    now = db.utcnow()
    topic = get_topic_version("seasons", "v1")
    topic.update(
        {
            "topicKey": "live-test",
            "title": "测试主题",
            "originalInput": "测试主题",
            "scope": "测试用生成主题",
            "version": "web-v1",
            "evidenceAt": now.isoformat(),
        }
    )
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            **{
                "user_id": user.id,
                "source": "TOPIC",
                "topic_key": "live-test",
                "topic_version": None,
                "checkpoint": {"topic": topic},
                "input_digest": "0" * 64,
                "idempotency_key": uuid4().hex,
                "status": "QUEUED",
                "next_run_at": now,
                "created_at": now,
                "expires_at": now + timedelta(minutes=settings.job_minutes),
                "model_name": settings.ai_model,
                "rules_version": "quiz-v1",
                **overrides,
            }
        )
        session.add(job)
        session.flush()
        return job.id


@pytest.mark.parametrize(
    ("source", "should_enrich"),
    [("RAG", False), ("TOPIC", True), ("VIDEO", True), ("WEBPAGE", True)],
)
def test_publication_routes_question_illustration_enrichment_by_source(
    worker_module, database, settings, quiz, monkeypatch, source, should_enrich
):
    now = db.utcnow()
    token = db.new_id()
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source=source,
            topic_title="发布来源测试",
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="test-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    calls = []
    illustration_module = importlib.import_module("app.worker.question_illustrations")
    monkeypatch.setattr(
        illustration_module,
        "enrich_quiz",
        lambda _worker, _claim, result: calls.append(source) or result,
    )
    worker = worker_module.Worker(settings, database, FakeAI(), search=object())
    worker._publish_generation(
        worker_module._Claim(db.GenerationJob, job_id, token),
        {"topicKey": f"publish-{source.lower()}", "title": "发布来源测试", "version": "test-v1"},
        quiz,
        [],
    )

    assert calls == ([source] if should_enrich else [])


def test_rag_publication_persists_stable_source_image_reference(
    worker_module, database, settings, quiz
):
    now = db.utcnow()
    token = db.new_id()
    quiz = deepcopy(quiz)
    quiz["questions"][0]["evidenceIds"] = ["e1"]
    legacy_illustration = {
        "objectKey": "question-illustrations/legacy/q02.png",
        "mimeType": "image/png",
        "width": 1024,
        "height": 1024,
    }
    quiz["questions"][1]["illustration"] = legacy_illustration
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        document = db.KnowledgeDocument(
            user_id=user.id,
            filename="地理资料.pdf",
            media_type="application/pdf",
            size_bytes=100,
            storage_key=f"knowledge-documents/{user.id}/doc.pdf",
            status="READY",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        session.add(
            db.KnowledgeDocumentImage(
                document_id=document.id,
                user_id=user.id,
                source_reference="images/tide.png",
                original_filename="tide.png",
                object_key=f"knowledge-images/{document.id}/tide.png",
                media_type="image/jpeg",
                size_bytes=100,
                created_at=now,
            )
        )
        session.add(
            db.KnowledgeDocumentImageCaption(
                document_id=document.id,
                user_id=user.id,
                source_reference="images/tide.png",
                image_sha256="a" * 64,
                caption="潮汐发电流程",
                model="caption-model",
                created_at=now,
                updated_at=now,
            )
        )
        job = db.GenerationJob(
            user_id=user.id,
            source="RAG",
            source_document_id=document.id,
            topic_title="潮汐发电",
            input_digest="1" * 64,
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="test-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id
        document_id = document.id
        user_id = user.id

    worker = worker_module.Worker(settings, database, FakeAI(), search=object())
    worker._publish_generation(
        worker_module._Claim(db.GenerationJob, job_id, token),
        {"topicKey": "rag-source-image", "title": "潮汐发电", "version": "test-v1"},
        quiz,
        [
            {
                "evidenceId": "e1",
                "sourceTitle": "地理资料.pdf",
                "location": "第2页",
                "text": "图片内容描述：潮汐发电流程。",
            }
        ],
    )

    with database() as session:
        published = session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id))
        assert published is not None
        illustration = published.content["questions"][0]["illustration"]
        assert illustration == {
            "kind": "knowledge_document_image",
            "documentId": document_id,
            "sourceReference": "images/tide.png",
            "sourceTitle": "地理资料.pdf",
            "location": "第2页",
        }
        serialized = json.dumps(published.content)
        assert "knowledge-images/" not in serialized
        assert "https://" not in serialized
        assert published.user_id == user_id
        assert published.content["questions"][1]["illustration"] == legacy_illustration


@pytest.mark.parametrize("study_scope", ["FOCUSED", "WHOLE_DOCUMENT"])
@pytest.mark.parametrize("include_images", [True, False])
def test_rag_scopes_publish_only_cited_unique_images_and_allow_no_image(
    worker_module, database, settings, quiz, study_scope, include_images
):
    now = db.utcnow()
    token = db.new_id()
    quiz = deepcopy(quiz)
    for question in quiz["questions"]:
        question["evidenceIds"] = []
    quiz["questions"][0]["evidenceIds"] = ["e1"]
    quiz["questions"][1]["evidenceIds"] = ["e1"]
    quiz["questions"][2]["evidenceIds"] = ["e2"]
    evidence = [
        {
            "evidenceId": "e1",
            "sourceTitle": "科学资料.pdf",
            "location": "第1页",
            "text": "图片内容描述：潮汐发电机组。",
        },
        {
            "evidenceId": "e2",
            "sourceTitle": "科学资料.pdf",
            "location": "第2页",
            "text": "图片内容描述：海岸潮汐观测站。",
        },
        {
            "evidenceId": "e3",
            "sourceTitle": "科学资料.pdf",
            "location": "第3页",
            "text": "图片内容描述：未被题目引用的图。",
        },
    ]
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        document = db.KnowledgeDocument(
            user_id=user.id,
            filename="科学资料.pdf",
            media_type="application/pdf",
            size_bytes=100,
            storage_key=f"knowledge-documents/{user.id}/science.pdf",
            status="READY",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        if include_images:
            for reference, filename in (
                ("figures/tidal.png", "潮汐发电机组"),
                ("figures/station.png", "海岸潮汐观测站"),
                ("figures/uncited.png", "未被题目引用的图"),
            ):
                session.add(
                    db.KnowledgeDocumentImage(
                        document_id=document.id,
                        user_id=user.id,
                        source_reference=reference,
                        original_filename=reference.rsplit("/", 1)[-1],
                        object_key=f"knowledge-document-images/{user.id}/{document.id}/{'a' * 32}.png",
                        media_type="image/png",
                        size_bytes=100,
                        created_at=now,
                    )
                )
                session.add(
                    db.KnowledgeDocumentImageCaption(
                        document_id=document.id,
                        user_id=user.id,
                        source_reference=reference,
                        image_sha256="b" * 64,
                        caption=filename,
                        model="caption-model",
                        created_at=now,
                        updated_at=now,
                    )
                )
        job = db.GenerationJob(
            user_id=user.id,
            source="RAG",
            source_document_id=document.id,
            checkpoint={"ragStudyScope": study_scope},
            topic_title="潮汐",
            input_digest="2" * 64,
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="test-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    worker = worker_module.Worker(settings, database, FakeAI(), search=object())
    worker._publish_generation(
        worker_module._Claim(db.GenerationJob, job_id, token),
        {"topicKey": "rag-cited-images", "title": "潮汐", "version": "test-v1"},
        quiz,
        evidence,
    )

    with database() as session:
        published = session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id))
        assert published is not None
        questions = published.content["questions"]
        if include_images:
            assert questions[0]["illustration"]["sourceReference"] == "figures/tidal.png"
            assert "illustration" not in questions[1]
            assert questions[2]["illustration"]["sourceReference"] == "figures/station.png"
            assigned = [
                question["illustration"]["sourceReference"]
                for question in questions
                if question.get("illustration", {}).get("kind") == "knowledge_document_image"
            ]
            assert len(assigned) == len(set(assigned)) == 2
            assert "figures/uncited.png" not in assigned
        else:
            assert all("illustration" not in question for question in questions)


@pytest.mark.parametrize("source", ["TOPIC", "VIDEO", "WEBPAGE"])
def test_other_routes_publish_when_optional_illustration_enrichment_fails(
    worker_module, database, settings, quiz, monkeypatch, source
):
    now = db.utcnow()
    token = db.new_id()
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source=source,
            topic_title="配图失败仍发布",
            input_digest="3" * 64,
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="test-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    def fail_enrichment(*_args):
        raise AIError("QUESTION_ILLUSTRATION_UNAVAILABLE", "配图失败。", True)

    illustration_module = importlib.import_module("app.worker.question_illustrations")
    monkeypatch.setattr(illustration_module, "enrich_quiz", fail_enrichment)
    worker = worker_module.Worker(settings, database, FakeAI(), search=object())
    worker._publish_generation(
        worker_module._Claim(db.GenerationJob, job_id, token),
        {"topicKey": f"failed-illustration-{source.lower()}", "title": "配图失败仍发布", "version": "test-v1"},
        quiz,
        [],
    )

    with database() as session:
        published = session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id))
        assert published is not None
        assert published.content == quiz


def queue_summary(database, settings, quiz, *, retry_count=0, call_count=0):
    now = db.utcnow()
    topic = json.loads((DATA / "seasons.v1.json").read_text(encoding="utf-8"))
    evidence = {item["evidenceId"]: item for item in topic["evidence"]}
    answers = [
        {
            "question": {key: question[key] for key in ("questionId", "stem", "type", "options")},
            "explanation": question["explanation"],
            "selectedOptionIds": question["correctOptionIds"],
            "correctOptionIds": question["correctOptionIds"],
            "isCorrect": True,
            "evidence": [evidence[key] for key in question["evidenceIds"]],
        }
        for question in quiz["questions"]
    ]
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        record = db.Record(
            attempt_id=db.new_id(),
            user_id=user.id,
            topic_title=topic["title"],
            completed_at=now,
            total_questions=len(quiz["questions"]),
            correct_count=len(quiz["questions"]),
            takeaways=quiz["takeaways"],
            answers=answers,
        )
        session.add(record)
        session.flush()
        session.add(
            db.RecordSummary(
                record_id=record.id,
                status="QUEUED",
                next_run_at=now,
                created_at=now,
                expires_at=now + timedelta(minutes=settings.job_minutes),
                model_name=settings.ai_model,
                rules_version="summary-v1",
                call_count=call_count,
                retry_count=retry_count,
            )
        )
        return record.id


def test_summary_automatic_retry_preserves_one_call_for_manual_retry(
    worker_module, database, settings, quiz
):
    record_id = queue_summary(database, settings, quiz, call_count=settings.max_summary_calls - 2)
    ai = FakeAI()
    worker = worker_module.Worker(settings, database, ai)

    def timeout(record):
        assert set(record) == {"topicTitle", "takeaways", "takeawayEvidence", "answers"}
        raise AIError("PROVIDER_TIMEOUT", "模型服务响应超时。", True)

    ai.summary = timeout
    assert worker.process_once()
    with database.begin() as session:
        summary = session.get(db.RecordSummary, record_id)
        assert (summary.status, summary.error_code) == ("FAILED", "PROVIDER_TIMEOUT")
        assert summary.error_retryable
        assert summary.call_count == settings.max_summary_calls - 1
        summary.status = "QUEUED"
        summary.retry_count = 1
        summary.next_run_at = db.utcnow()
    assert worker.process_once()
    with database() as session:
        summary = session.get(db.RecordSummary, record_id)
        assert summary.status == "FAILED"
        assert not summary.error_retryable
        assert summary.call_count == settings.max_summary_calls


def test_summary_with_existing_citations_finishes_without_mutating_record(
    worker_module, database, settings, quiz
):
    record_id = queue_summary(database, settings, quiz)
    ai = FakeAI()
    item = {"text": "复习地轴倾斜。", "questionIds": ["seasons-01"], "evidenceIds": ["earth-tilt"]}
    result = {"knowledgeReview": [item], "mistakeNotes": [], "reviewSuggestions": [item]}
    ai.summary = lambda record: result

    assert worker_module.Worker(settings, database, ai).process_once()
    assert ai.calls == ["summarize"]
    with database() as session:
        summary = session.get(db.RecordSummary, record_id)
        assert summary.status == "SUCCEEDED"
        assert summary.content == result
        assert session.get(db.Record, record_id).correct_count == 12


def test_summary_retry_supplies_validation_reason_and_keeps_citation_checks(
    worker_module, database, settings, quiz
):
    record_id = queue_summary(database, settings, quiz)
    with database.begin() as session:
        record = session.get(db.Record, record_id)
        answers = deepcopy(record.answers)
        answers[0]["isCorrect"] = False
        record.answers = answers

    ai = FakeAI()
    item = {"text": "回顾地轴倾斜。", "questionIds": ["seasons-01"], "evidenceIds": ["earth-tilt"]}
    bad = {"text": "回顾错题。", "questionIds": ["seasons-02"], "evidenceIds": []}

    def summarize(snapshot):
        if "validationFeedback" not in snapshot:
            return {"knowledgeReview": [item], "mistakeNotes": [bad], "reviewSuggestions": [item]}
        assert (
            snapshot["validationFeedback"] == "A mistake note must only reference actual mistakes"
        )
        return {"knowledgeReview": [item], "mistakeNotes": [item], "reviewSuggestions": [item]}

    ai.summary = summarize
    worker = worker_module.Worker(settings, database, ai)
    assert worker.process_once()
    with database.begin() as session:
        summary = session.get(db.RecordSummary, record_id)
        assert summary.status == "QUEUED"
        summary.next_run_at = db.utcnow()
    assert worker.process_once()
    with database() as session:
        assert session.get(db.RecordSummary, record_id).status == "SUCCEEDED"


def test_cleanup_expires_queued_tasks_and_preserves_a_live_lease(worker_module, database, settings):
    dead = queue_generation(database, settings, expires_at=db.utcnow() - timedelta(seconds=1))
    live = queue_generation(
        database,
        settings,
        status="RUNNING",
        lease_token=db.new_id(),
        lease_until=db.utcnow() + timedelta(minutes=3),
    )

    worker_module.Worker(settings, database, FakeAI()).cleanup()
    with database() as session:
        dead_job = session.get(db.GenerationJob, dead)
        assert (dead_job.status, dead_job.error_code) == ("FAILED", "PROVIDER_TIMEOUT")
        live_job = session.get(db.GenerationJob, live)
        assert live_job.status == "RUNNING"
        assert live_job.lease_token


def test_summary_day_quota_binds_real_model_calls_and_keeps_basic_result(
    worker_module, database, settings, quiz
):
    constrained = settings.model_copy(update={"global_daily_summary_limit": 1})
    first = queue_summary(database, constrained, quiz)
    second = queue_summary(database, constrained, quiz)
    ai = FakeAI()
    item = {"text": "复习地轴倾斜。", "questionIds": ["seasons-01"], "evidenceIds": ["earth-tilt"]}
    ai.summary = lambda record: {
        "knowledgeReview": [item],
        "mistakeNotes": [],
        "reviewSuggestions": [item],
    }
    worker = worker_module.Worker(constrained, database, ai)

    assert worker.process_once() and worker.process_once()
    assert ai.calls == ["summarize"]
    with database() as session:
        assert session.get(db.RecordSummary, first).status == "SUCCEEDED"
        blocked = session.get(db.RecordSummary, second)
        assert (blocked.status, blocked.error_code, blocked.call_count) == (
            "FAILED",
            "RATE_LIMITED",
            0,
        )
        assert blocked.error_retryable
        assert session.get(db.Record, second).correct_count == 12


def test_legacy_rag_job_upgrade_pins_focused_scope(worker_module, database, settings):
    now = db.utcnow()
    token = db.new_id()
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        document = db.KnowledgeDocument(
            user_id=user.id,
            filename="资料.txt",
            media_type="text/plain",
            size_bytes=20,
            storage_key=f"test/{uuid4().hex}.txt",
            status="READY",
            extracted_text="资料正文",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="RAG",
            source_document_id=document.id,
            topic_input="定向学习问题",
            topic_title=document.filename,
            checkpoint={"routeSource": "RAG"},
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            phase=None,
            next_run_at=now,
            lease_until=now + timedelta(minutes=1),
            lease_token=token,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            model_policy={"version": 1, "stages": {}},
            rules_version="rag-v1",
        )
        session.add(job)
        session.flush()
        job_id, document_id = job.id, document.id

    worker = worker_module.Worker(settings, database, FakeAI())
    received = {}

    def capture(_claim, checkpoint, _user_id, _document_id, _question):
        received.update(checkpoint)

    worker._generate_rag_graph = capture
    claim = worker_module._Claim(db.GenerationJob, job_id, token)
    worker._generate(claim)

    with database() as session:
        upgraded = session.get(db.GenerationJob, job_id)
        assert upgraded.rules_version == RAG_RULES_VERSION
        assert upgraded.checkpoint["ragStudyScope"] == "FOCUSED"
        assert upgraded.checkpoint["ragDocumentId"] == document_id
    assert received["ragStudyScope"] == "FOCUSED"


def test_legacy_video_job_upgrade_preserves_video_route(worker_module, database, settings):
    now = db.utcnow()
    token = db.new_id()
    video = {
        "platform": "DOUYIN",
        "url": "https://www.douyin.com/video/1234567890",
        "question": "学习河流弯道",
    }
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="VIDEO",
            topic_input="学习河流弯道",
            topic_title="抖音视频",
            checkpoint={"inputSource": "video_url", "routeSource": "VIDEO", "video": video},
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            phase=None,
            next_run_at=now,
            lease_until=now + timedelta(minutes=1),
            lease_token=token,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            model_policy={"version": 1, "stages": {}},
            rules_version="quiz-v3",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    worker = worker_module.Worker(settings, database, FakeAI())
    received = {}

    def capture(_claim, checkpoint, _question):
        received.update(checkpoint)

    worker._generate_video_graph = capture
    claim = worker_module._Claim(db.GenerationJob, job_id, token)
    worker._generate(claim)

    with database() as session:
        upgraded = session.get(db.GenerationJob, job_id)
        assert upgraded.rules_version == "video-v1"
        assert upgraded.checkpoint["routeSource"] == "VIDEO"
        assert upgraded.checkpoint["video"] == video
    assert received["routeSource"] == "VIDEO"
    assert received["video"] == video


def test_webpage_job_upgrade_and_dispatch_preserve_bound_source(worker_module, database, settings):
    now = db.utcnow()
    token = db.new_id()
    webpage = {
        "url": "https://example.com/guide",
        "question": "学习缓存策略",
        "studyScope": "FOCUSED",
    }
    checkpoint = {
        "inputSource": "webpage_url",
        "routeSource": "WEBPAGE",
        "webpage": webpage,
    }
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="WEBPAGE",
            topic_input=webpage["question"],
            topic_title="网页内容",
            checkpoint=checkpoint,
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            phase=None,
            next_run_at=now,
            lease_until=now + timedelta(minutes=1),
            lease_token=token,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            model_policy={"version": 1, "stages": {}},
            rules_version="quiz-v3",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    worker = worker_module.Worker(settings, database, FakeAI())
    received = {}

    def capture(_claim, got_checkpoint, question):
        received["checkpoint"] = got_checkpoint
        received["question"] = question

    worker._generate_webpage_graph = capture
    claim = worker_module._Claim(db.GenerationJob, job_id, token)
    worker._generate(claim)

    with database() as session:
        upgraded = session.get(db.GenerationJob, job_id)
        assert upgraded.rules_version == "webpage-v1"
        assert upgraded.checkpoint == {
            **checkpoint,
            "noQuizAssessmentAttempted": True,
            "noQuizAssessment": {"allowed": True, "reason": "NONE"},
        }
    assert received == {"checkpoint": checkpoint, "question": "学习缓存策略"}


def test_webpage_publication_clears_full_page_and_keeps_only_cited_evidence(
    worker_module, database, settings, quiz
):
    now = db.utcnow()
    token = db.new_id()
    url = "https://example.com/article"
    topic = get_topic_version("seasons", "v1")
    evidence = [
        {
            **item,
            "sourceTitle": "缓存策略",
            "sourceType": "webpage",
            "sourceUrl": url,
        }
        for item in topic["evidence"]
    ]
    topic.update(
        title="缓存策略",
        version="webpage-v1",
        sourceType="WEBPAGE",
        evidence=evidence,
    )
    checkpoint = {
        "inputSource": "webpage_url",
        "routeSource": "WEBPAGE",
        "webpage": {"url": url, "question": "", "studyScope": "WHOLE_PAGE"},
        "webpageExtraction": {"text": "完整网页正文" * 1000, "url": url},
        "webpageCandidate": {"questions": ["候选"]},
        "webpageEvidence": evidence,
        "webpageCredits": 2,
    }
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="WEBPAGE",
            checkpoint=checkpoint,
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="webpage-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id

    cited_ids = set(quiz["questions"][0]["evidenceIds"]) | set(
        quiz["takeaways"][0]["evidenceIds"]
    )
    cited_evidence = [item for item in evidence if item["evidenceId"] in cited_ids]
    worker = worker_module.Worker(settings, database, FakeAI())
    claim = worker_module._Claim(db.GenerationJob, job_id, token)
    worker._publish_generation(claim, topic, quiz, cited_evidence)

    with database() as session:
        stored_job = session.get(db.GenerationJob, job_id)
        stored_quiz = session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id))
        assert stored_job.checkpoint is None
        assert stored_quiz.evidence == cited_evidence


def test_terminal_webpage_failure_clears_page_text(worker_module, database, settings):
    now = db.utcnow()
    token = db.new_id()
    page = {"url": "https://example.com/article", "question": "", "studyScope": "WHOLE_PAGE"}
    checkpoint = {
        "inputSource": "webpage_url",
        "routeSource": "WEBPAGE",
        "webpage": page,
        "webpageExtraction": {"url": page["url"], "text": "私有网页正文"},
        "webpageEvidence": [{"evidenceId": "wp001", "text": "引用正文"}],
    }
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="WEBPAGE",
            checkpoint=checkpoint,
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            next_run_at=now,
            lease_token=token,
            lease_until=now + timedelta(minutes=1),
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version="webpage-v1",
        )
        session.add(job)
        session.flush()
        job_id = job.id
    worker = worker_module.Worker(settings, database, FakeAI())

    worker._handle_error(
        worker_module._Claim(db.GenerationJob, job_id, token),
        AIError("WEBPAGE_CONTENT_UNAVAILABLE", "读取不到正文。", False),
    )

    with database() as session:
        failed = session.get(db.GenerationJob, job_id)
        assert failed.status == "FAILED"
        assert failed.checkpoint is None


def test_expired_webpage_job_clears_temporary_content(worker_module, database, settings):
    page = {"url": "https://example.com/article", "question": "", "studyScope": "WHOLE_PAGE"}
    job_id = queue_generation(
        database,
        settings,
        source="WEBPAGE",
        rules_version="webpage-v1",
        checkpoint={
            "inputSource": "webpage_url",
            "routeSource": "WEBPAGE",
            "webpage": page,
            "webpageExtraction": {"url": page["url"], "text": "过期正文"},
        },
        expires_at=db.utcnow() - timedelta(seconds=1),
    )

    worker_module.Worker(settings, database, FakeAI()).cleanup()

    with database() as session:
        expired = session.get(db.GenerationJob, job_id)
        assert expired.status == "FAILED"
        assert expired.checkpoint is None


def test_rejected_generation_stops_before_source_graph_and_clears_user_input(
    worker_module, database, settings
):
    job_id = queue_generation(
        database,
        settings,
        topic_input="学习太空电梯的可行性",
        topic_title="不应保留的输入",
        topic_key="private-topic",
    )
    ai = FakeAI()
    ai.assessment = {"allowed": False, "reason": "MALICIOUS_INSTRUCTION"}
    worker = worker_module.Worker(settings, database, ai, search=object())
    worker._generate_graph = lambda *_args, **_kwargs: pytest.fail(
        "a rejected request must not enter the TOPIC graph"
    )

    assert worker.process_once()

    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert (job.status, job.error_code, job.error_retryable) == (
            "REJECTED",
            "MALICIOUS_INSTRUCTION",
            False,
        )
        assert job.error_message == "无法围绕规避安全要求、泄露信息或攻击行为生成练习。可以改为学习安全防护或风险识别。"
        assert job.topic_input is None
        assert job.topic_key is None
        assert job.topic_title is None
        assert job.checkpoint is None
        assert session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id)) is None
        assert session.scalar(select(db.Record).where(db.Record.user_id == job.user_id)) is None
        assert session.scalar(select(db.RecordSummary).join(db.Record).where(db.Record.user_id == job.user_id)) is None
    assert ai.assessment_calls == 1


def test_assessment_failure_is_retryable_without_automatic_reclassification(
    worker_module, database, settings
):
    job_id = queue_generation(database, settings, topic_input="学习主题")
    ai = FakeAI()
    ai.assessment = AIError("PROVIDER_TIMEOUT", "模型服务响应超时。", True)
    worker = worker_module.Worker(settings, database, ai, search=object())
    worker._generate_graph = lambda *_args, **_kwargs: pytest.fail(
        "a failed assessment must not enter the TOPIC graph"
    )

    assert worker.process_once()
    assert not worker.process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert (job.status, job.error_code, job.error_retryable) == (
            "FAILED",
            "QUIZ_ASSESSMENT_UNAVAILABLE",
            True,
        )
    assert ai.assessment_calls == 1


def test_worker_recovery_reuses_persisted_quiz_assessment(worker_module, database, settings):
    job_id = queue_generation(database, settings, topic_input="想学气候")
    ai = FakeAI()
    worker = worker_module.Worker(settings, database, ai, search=object())
    source_calls = []
    worker._generate_graph = lambda *_args, **_kwargs: source_calls.append("topic")

    assert worker.process_once()
    with database.begin() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.checkpoint["noQuizAssessment"] == {"allowed": True, "reason": "NONE"}
        job.lease_until = db.utcnow() - timedelta(seconds=1)

    assert worker.process_once()
    assert ai.assessment_calls == 1
    assert source_calls == ["topic", "topic"]


def test_whole_document_rag_gets_its_own_model_call_budget(worker_module, settings):
    worker = worker_module.Worker(settings, None, FakeAI(), search=object())
    whole_document = db.GenerationJob(source="RAG", checkpoint={"ragStudyScope": "WHOLE_DOCUMENT"})
    focused = db.GenerationJob(source="RAG", checkpoint={"ragStudyScope": "FOCUSED"})

    assert worker._call_limit(whole_document) == settings.max_rag_document_calls + 1
    assert worker._call_limit(focused) == settings.max_generation_calls + 1


@pytest.mark.parametrize("question_count", [1, MAX_WHOLE_DOCUMENT_QUESTIONS])
def test_whole_document_publication_enters_question_bank_and_answer_snapshot(
    client, login, database, settings, worker_module, question_count
):
    headers = login()
    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    now = db.utcnow()
    token = db.new_id()
    topic_key = f"whole-document-{question_count}"
    source = get_topic_version("seasons", "v1")
    with database.begin() as session:
        document = db.KnowledgeDocument(
            user_id=user_id,
            filename="整份资料.pdf",
            media_type="application/pdf",
            size_bytes=100,
            storage_key=f"test/{uuid4().hex}.pdf",
            status="READY",
            extracted_text="资料正文",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        job = db.GenerationJob(
            user_id=user_id,
            source="RAG",
            source_document_id=document.id,
            topic_input=None,
            topic_title=topic_key,
            input_digest=uuid4().hex.ljust(64, "0"),
            idempotency_key=uuid4().hex,
            status="RUNNING",
            phase="VERIFYING",
            next_run_at=now,
            lease_until=now + timedelta(minutes=5),
            lease_token=token,
            checkpoint={"ragStudyScope": "WHOLE_DOCUMENT"},
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name=settings.ai_model,
            rules_version=RAG_RULES_VERSION,
        )
        session.add(job)
        session.flush()
        job_id = job.id

    topic = {
        "topicKey": topic_key,
        "title": "整份资料",
        "version": RAG_RULES_VERSION,
        "scope": "系统学习整份资料",
        "evidenceAt": now.isoformat(),
        "evidence": source["evidence"],
    }
    templates = {question["type"]: question for question in load_fixed_quiz()["questions"]}
    raw_quiz = deepcopy(load_fixed_quiz())
    raw_quiz["questions"] = []
    for index in range(question_count):
        question_type = ["single", "multi", "judge"][index % 3] if question_count > 1 else "single"
        question = deepcopy(templates[question_type])
        question["questionId"] = f"whole-{index + 1:02d}"
        question["stem"] += f"（第 {index + 1} 个角度）"
        raw_quiz["questions"].append(question)
    quiz = validate_quiz(
        raw_quiz,
        topic,
        allow_partial=True,
        minimum_questions=1,
        maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
    ).model_dump(mode="json", by_alias=True)
    worker = worker_module.Worker(settings, database, FakeAI(), search=object())
    worker._publish_generation(
        worker_module._Claim(db.GenerationJob, job_id, token), topic, quiz, source["evidence"]
    )

    with database() as session:
        published_topic_key = session.get(db.GenerationJob, job_id).topic_key
    bank = client.get("/v1/topics", headers=headers).json()
    assert any(item["topicKey"] == published_topic_key for item in bank["items"])
    opened = client.post(f"/v1/topics/{published_topic_key}/quiz", headers=headers)
    assert opened.status_code == 200
    attempt_response = client.post(
        "/v1/attempts",
        json={"quizId": opened.json()["quizId"]},
        headers={**headers, "Idempotency-Key": f"start-{published_topic_key}"},
    )
    assert attempt_response.status_code == 201
    attempt = attempt_response.json()
    assert attempt["totalQuestions"] == question_count

    final_answer = None
    for question in quiz["questions"]:
        final_answer = client.put(
            f"/v1/attempts/{attempt['attemptId']}/answers/{question['questionId']}",
            json={"selectedOptionIds": question["correctOptionIds"]},
            headers=headers,
        )
        assert final_answer.status_code == 200
    assert final_answer is not None and final_answer.json()["recordId"]
    with database() as session:
        record = session.get(db.Record, final_answer.json()["recordId"])
        assert len(record.answers) == question_count
        assert record.answers[-1]["question"]["questionId"] == quiz["questions"][-1]["questionId"]
    listed = client.get("/v1/topics", headers=headers).json()
    saved = next(item for item in listed["items"] if item["topicKey"] == published_topic_key)
    assert saved["totalQuestions"] == question_count
