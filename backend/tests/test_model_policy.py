import pytest
from pydantic import ValidationError

from app.config import Settings


def test_stage_policy_inherits_global_and_excludes_credentials():
    settings = Settings(
        _env_file=None,
        dashscope_api_key="private-key",
        quiz_stage_models={
            "generation": {"provider": "qwen", "model": "candidate", "timeout": 60},
        },
    )
    policy = settings.quiz_model_policy()
    assert policy["stages"]["generation"]["model"] == "candidate"
    assert policy["stages"]["review"]["model"] == settings.qwen_model
    assert policy["stages"]["review"]["timeout"] == settings.model_timeout
    assert "private-key" not in str(policy)


@pytest.mark.parametrize(
    "stage,model",
    [
        ("unknown", {"provider": "qwen", "model": "x", "timeout": 1}),
        ("review", {"provider": "bad", "model": "x", "timeout": 1}),
        ("review", {"provider": "qwen", "model": "", "timeout": 1}),
        ("review", {"provider": "qwen", "model": "x", "timeout": 0}),
        ("review", {"provider": "qwen", "model": "x", "timeout": 1, "thinking": "on"}),
    ],
)
def test_invalid_stage_configuration_is_rejected(stage, model):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, quiz_stage_models={stage: model})


def test_explicit_provider_requires_its_own_credentials():
    settings = Settings(
        _env_file=None,
        deepseek_api_key="",
        quiz_stage_models={"review": {"provider": "deepseek", "model": "candidate", "timeout": 60}},
    )
    with pytest.raises(ValueError, match="review"):
        settings.quiz_model_policy()


def test_migrated_job_policy_and_call_record_round_trip(client, login, database):
    from app.db import GenerationJob, GenerationModelCall, utcnow

    response = client.post(
        "/v1/generation-jobs",
        json={"topic": "四季变化"},
        headers={**login(), "Idempotency-Key": "model-policy-migration"},
    )
    assert response.status_code == 202
    job_id = response.json()["jobId"]
    with database.begin() as session:
        job = session.get(GenerationJob, job_id)
        assert job.model_policy["version"] == 1
        assert set(job.model_policy["stages"]) == {
            "planning",
            "sources",
            "generation",
            "review",
            "repair",
        }
        session.add(
            GenerationModelCall(
                job_id=job_id,
                call_number=1,
                stage="generation",
                provider="qwen",
                model="model-name",
                status="pending",
                started_at=utcnow(),
            )
        )
    with database() as session:
        job = session.get(GenerationJob, job_id)
        assert job.model_policy["version"] == 1
        assert "key" not in str(job.model_policy).lower()
        assert (
            session.query(GenerationModelCall).filter_by(job_id=job_id).one().input_tokens is None
        )


@pytest.mark.parametrize(
    "method,stage",
    [
        ("plan_topic", "planning"),
        ("assess_sources", "sources"),
        ("generate_grounded", "generation"),
        ("review_grounded", "review"),
        ("repair_grounded", "repair"),
    ],
)
def test_worker_routes_each_graph_stage_from_job_snapshot(
    monkeypatch, database, settings, method, stage
):
    from datetime import timedelta
    from types import SimpleNamespace

    from app import db
    from app.worker import queue

    now = db.utcnow()
    policy = Settings(
        _env_file=None,
        dashscope_api_key="test-qwen-key",
        quiz_stage_models={stage: {"provider": "qwen", "model": f"qwen-{stage}", "timeout": 30}},
    ).quiz_model_policy()

    class RoutedAI:
        provider = "qwen"

        def __init__(self, _key, model, _timeout, *_args):
            self.model = model
            self.called = False

        def __getattr__(self, name):
            def call(*_args):
                from app.worker.ai import _last_model_usage

                _last_model_usage.set(
                    {"input_tokens": 1200, "cached_input_tokens": 300, "output_tokens": 250}
                )
                self.called = True
                return {"ok": name}

            return call

    monkeypatch.setattr(queue, "QwenAI", RoutedAI)
    monkeypatch.setattr(queue, "DeepSeekAI", RoutedAI)
    base_ai = SimpleNamespace(model="baseline", provider="qwen")
    with database.begin() as session:
        user = db.User(app_id="test-wechat", openid=f"route-{method}")
        session.add(user)
        session.flush()
        job = db.GenerationJob(
            user_id=user.id,
            source="TOPIC",
            input_digest="f" * 64,
            idempotency_key=f"route-{method}",
            status="QUEUED",
            next_run_at=now,
            created_at=now,
            expires_at=now + timedelta(minutes=10),
            model_name="baseline",
            rules_version="quiz-v3",
            model_policy=policy,
        )
        session.add(job)
        session.flush()
        job_id = job.id
    worker_settings = type(settings).model_validate(
        {**settings.model_dump(), "dashscope_api_key": "test-qwen-key"}
    )
    worker = queue.Worker(worker_settings, database, base_ai)
    claim = worker._claim(db.GenerationJob)

    def operation(*_args):
        raise AssertionError("The original client must not be called for a snapshotted stage")

    operation.__name__ = method
    result = worker._model_call(claim, operation, {})
    assert result == {"ok": method}
    with database() as session:
        call = session.query(db.GenerationModelCall).filter_by(job_id=job_id).one()
        assert (call.stage, call.provider, call.model, call.status) == (
            stage,
            "qwen",
            f"qwen-{stage}",
            "succeeded",
        )
        assert call.duration_ms is not None
        assert (call.input_tokens, call.cached_input_tokens, call.output_tokens) == (1200, 300, 250)


def test_failed_provider_call_is_recorded_and_late_response_cannot_become_current(
    database, settings
):
    from datetime import timedelta
    from types import SimpleNamespace

    from app import db
    from app.worker import queue
    from app.worker.ai import AIError

    now = db.utcnow()
    policy = Settings(_env_file=None).quiz_model_policy()

    def enqueue(key):
        with database.begin() as session:
            user = db.User(app_id="test-wechat", openid=f"failure-{key}")
            session.add(user)
            session.flush()
            job = db.GenerationJob(
                user_id=user.id,
                source="TOPIC",
                input_digest="e" * 64,
                idempotency_key=key,
                status="QUEUED",
                next_run_at=now,
                created_at=now,
                expires_at=now + timedelta(minutes=10),
                model_name="qwen-flash",
                rules_version="quiz-v3",
                model_policy=policy,
            )
            session.add(job)
            session.flush()
            return job.id

    worker = queue.Worker(settings, database, SimpleNamespace(model="test-model"))
    failed_job_id = enqueue("failed-call")
    failed_claim = worker._claim(db.GenerationJob)

    def fail(_topic):
        raise AIError("PROVIDER_UNAVAILABLE", "unavailable", True)

    fail.__name__ = "generate"
    with pytest.raises(AIError):
        worker._model_call(failed_claim, fail, {})
    with database() as session:
        call = session.query(db.GenerationModelCall).filter_by(job_id=failed_job_id).one()
        assert call.status == "failed" and call.duration_ms is not None
        assert session.get(db.GenerationJob, failed_job_id).call_count == 1

    late_job_id = enqueue("late-call")
    late_claim = worker._claim(db.GenerationJob)

    def return_after_lease_loss(_topic):
        with database.begin() as session:
            row = session.get(db.GenerationJob, late_job_id)
            row.lease_token = db.new_id()
        return {"discard": True}

    return_after_lease_loss.__name__ = "generate"
    assert worker._model_call(late_claim, return_after_lease_loss, {}) == {"discard": True}
    with database() as session:
        call = session.query(db.GenerationModelCall).filter_by(job_id=late_job_id).one()
        assert call.status == "succeeded_late"
        assert session.query(db.Quiz).filter_by(job_id=late_job_id).count() == 0
