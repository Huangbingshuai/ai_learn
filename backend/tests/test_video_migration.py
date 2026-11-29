import os
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command


def test_video_source_migration_preserves_existing_jobs():
    url = os.getenv(
        "QINGZHI_TEST_DATABASE_URL",
        "postgresql+psycopg://qingzhi:qingzhi-local@127.0.0.1:55432/qingzhi_test",
    )
    schema = f"test_{uuid4().hex}"
    control = create_engine(url)
    with control.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0027_question_creation_dates")
            user_id = str(uuid4())
            connection.execute(
                text("INSERT INTO users (id, app_id, openid) VALUES (:id, 'test', 'migration')"),
                {"id": user_id},
            )
            now = connection.execute(text("SELECT now()")).scalar_one()
            job_ids = {"TOPIC": str(uuid4()), "RAG": str(uuid4())}
            for source, job_id in job_ids.items():
                connection.execute(
                    text(
                        "INSERT INTO generation_jobs "
                        "(id, user_id, source, topic_input, input_digest, idempotency_key, "
                        "status, call_count, lease_count, repaired, error_retryable, next_run_at, "
                        "created_at, expires_at, model_name, rules_version, checkpoint) "
                        "VALUES (:id, :user, :source, :input, :digest, :key, 'QUEUED', "
                        "0, 0, false, false, :now, :now, :expires, 'test-model', 'quiz-v1', "
                        "CAST(:checkpoint AS jsonb))"
                    ),
                    {
                        "id": job_id,
                        "user": user_id,
                        "source": source,
                        "input": source.lower(),
                        "digest": (source.lower() * 32)[:64],
                        "key": f"{source.lower()}-key",
                        "now": now,
                        "expires": now,
                        "checkpoint": '{"inputSource":"question"}',
                    },
                )
            before = connection.execute(
                text(
                    "SELECT id, source, topic_input, input_digest, idempotency_key, checkpoint "
                    "FROM generation_jobs ORDER BY source"
                )
            ).all()
            command.upgrade(config, "head")
            after = connection.execute(
                text(
                    "SELECT id, source, topic_input, input_digest, idempotency_key, checkpoint "
                    "FROM generation_jobs ORDER BY source"
                )
            ).all()
            assert after == before
            connection.execute(
                text(
                    "INSERT INTO generation_jobs "
                        "(id, user_id, source, input_digest, idempotency_key, status, call_count, "
                        "lease_count, repaired, error_retryable, next_run_at, created_at, expires_at, "
                        "model_name, rules_version) VALUES (:id, :user, 'VIDEO', :digest, "
                        "'video-key', 'QUEUED', 0, 0, false, false, :now, :now, :expires, "
                        "'test-model', 'video-v1')"
                ),
                {
                    "id": str(uuid4()),
                    "user": user_id,
                    "digest": "v" * 64,
                    "now": now,
                    "expires": now,
                },
            )
    finally:
        engine.dispose()
        with control.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()
