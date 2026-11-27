import importlib
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app import db
from app.worker.ai import AIError
from tests.topic_fixtures import get_topic_version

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
        self.verdicts = []
        self.generation = None
        self.summary = None

    def summarize(self, record):
        self.calls.append("summarize")
        return self.summary(record)


def queue_generation(database, settings, **overrides):
    now = db.utcnow()
    topic = get_topic_version("seasons", "v1")
    topic.update({
        "topicKey": "live-test", "title": "测试主题", "originalInput": "测试主题",
        "scope": "测试用生成主题", "version": "web-v1", "evidenceAt": now.isoformat(),
    })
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
        answers[0]['isCorrect'] = False
        record.answers = answers

    ai = FakeAI()
    item = {'text': '回顾地轴倾斜。', 'questionIds': ['seasons-01'], 'evidenceIds': ['earth-tilt']}
    bad = {'text': '回顾错题。', 'questionIds': ['seasons-02'], 'evidenceIds': []}
    def summarize(snapshot):
        if 'validationFeedback' not in snapshot:
            return {'knowledgeReview': [item], 'mistakeNotes': [bad], 'reviewSuggestions': [item]}
        assert snapshot['validationFeedback'] == 'A mistake note must only reference actual mistakes'
        return {'knowledgeReview': [item], 'mistakeNotes': [item], 'reviewSuggestions': [item]}

    ai.summary = summarize
    worker = worker_module.Worker(settings, database, ai)
    assert worker.process_once()
    with database.begin() as session:
        summary = session.get(db.RecordSummary, record_id)
        assert summary.status == 'QUEUED'
        summary.next_run_at = db.utcnow()
    assert worker.process_once()
    with database() as session:
        assert session.get(db.RecordSummary, record_id).status == 'SUCCEEDED'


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
