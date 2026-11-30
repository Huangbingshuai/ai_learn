import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command


def test_rejected_status_migration_preserves_existing_jobs():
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
            command.upgrade(config, "0030_webpage_generation_source")
            user_id = str(uuid4())
            existing_ids = {status: str(uuid4()) for status in ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED")}
            rejected_id = str(uuid4())
            connection.execute(
                text("INSERT INTO users (id, app_id, openid) VALUES (:id, 'test', 'migration')"),
                {"id": user_id},
            )
            now = connection.execute(text("SELECT now()")).scalar_one()
            for status, job_id in existing_ids.items():
                connection.execute(
                    text(
                        "INSERT INTO generation_jobs "
                        "(id, user_id, source, input_digest, idempotency_key, status, call_count, "
                        "lease_count, repaired, error_retryable, next_run_at, created_at, expires_at, "
                        "model_name, rules_version) "
                        "VALUES (:id, :user, 'TOPIC', :digest, :key, :status, "
                        "0, 0, false, false, :now, :now, :expires, 'test-model', 'quiz-v1')"
                    ),
                    {
                        "id": job_id,
                        "user": user_id,
                        "digest": f"{len(status)}" * 64,
                        "key": f"before-upgrade-{status}",
                        "status": status,
                        "now": now,
                        "expires": now + timedelta(hours=1),
                    },
                )

            command.upgrade(config, "head")
            connection.execute(
                text(
                    "INSERT INTO generation_jobs "
                    "(id, user_id, source, input_digest, idempotency_key, status, call_count, "
                    "lease_count, repaired, error_retryable, next_run_at, created_at, expires_at, "
                    "model_name, rules_version) "
                    "VALUES (:id, :user, 'TOPIC', :digest, 'rejected-after-upgrade', 'REJECTED', "
                    "0, 0, false, false, :now, :now, :expires, 'test-model', 'quiz-v1')"
                ),
                {
                    "id": rejected_id,
                    "user": user_id,
                    "digest": "b" * 64,
                    "now": now,
                    "expires": now + timedelta(hours=1),
                },
            )
            rows = connection.execute(
                text("SELECT id, status FROM generation_jobs ORDER BY id")
            ).all()
            assert {str(job_id): status for job_id, status in rows} == {
                **{job_id: status for status, job_id in existing_ids.items()},
                rejected_id: "REJECTED",
            }
    finally:
        engine.dispose()
        with control.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()
