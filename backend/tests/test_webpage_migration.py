import os
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command


def test_webpage_source_migration_preserves_existing_jobs_and_checkpoints():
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
            command.upgrade(config, "0028_video_generation_source")
            user_id = str(uuid4())
            connection.execute(
                text("INSERT INTO users (id, app_id, openid) VALUES (:id, 'test', 'migration')"),
                {"id": user_id},
            )
            now = connection.execute(text("SELECT now()")).scalar_one()
            old_jobs = {source: str(uuid4()) for source in ("TOPIC", "RAG", "VIDEO")}
            for source, job_id in old_jobs.items():
                checkpoint = f'{{"inputSource":"question","routeSource":"{source}"}}'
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
                        "checkpoint": checkpoint,
                    },
                )
            before = connection.execute(
                text("SELECT id, source, rules_version, checkpoint FROM generation_jobs ORDER BY source")
            ).all()
            command.upgrade(config, "head")
            after = connection.execute(
                text("SELECT id, source, rules_version, checkpoint FROM generation_jobs ORDER BY source")
            ).all()
            assert after == before
            connection.execute(
                text(
                    "INSERT INTO generation_jobs "
                    "(id, user_id, source, input_digest, idempotency_key, status, call_count, "
                    "lease_count, repaired, error_retryable, next_run_at, created_at, expires_at, "
                    "model_name, rules_version, checkpoint) VALUES (:id, :user, 'WEBPAGE', :digest, "
                    "'webpage-key', 'QUEUED', 0, 0, false, false, :now, :now, :expires, "
                    "'test-model', 'webpage-v1', CAST(:checkpoint AS jsonb))"
                ),
                {
                    "id": str(uuid4()),
                    "user": user_id,
                    "digest": "w" * 64,
                    "now": now,
                    "expires": now,
                    "checkpoint": '{"inputSource":"webpage_url","routeSource":"WEBPAGE"}',
                },
            )
    finally:
        engine.dispose()
        with control.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()
