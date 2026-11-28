"""Persist source quiz creation timestamps for mistake and favorite items."""

import hashlib
import json
import unicodedata

from alembic import op
import sqlalchemy as sa

revision = "0027_question_creation_dates"
down_revision = "0026_whole_doc_quiz_capacity"
branch_labels = None
depends_on = None


def _normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _fingerprint(question: dict) -> str | None:
    try:
        identity = {
            "type": question["type"],
            "stem": _normalized(question["stem"]),
            "options": sorted(_normalized(option["text"]) for option in question["options"]),
        }
        canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (KeyError, TypeError, AttributeError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade() -> None:
    op.add_column("mistake_items", sa.Column("question_created_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("favorite_items", sa.Column("question_created_at", sa.DateTime(timezone=True), nullable=True))

    connection = op.get_bind()
    wanted: set[tuple[str, str]] = set()
    for table in ("mistake_items", "favorite_items"):
        wanted.update(
            (row.topic_key, row.fingerprint)
            for row in connection.execute(sa.text(f"SELECT topic_key, fingerprint FROM {table}"))
        )

    if not wanted:
        return

    topic_keys = sorted({topic_key for topic_key, _ in wanted})
    query = sa.text(
        "SELECT topic_key, created_at, content FROM quizzes WHERE topic_key IN :topic_keys"
    ).bindparams(sa.bindparam("topic_keys", expanding=True))
    created_at_by_question: dict[tuple[str, str], list[object]] = {}
    for quiz in connection.execute(query, {"topic_keys": topic_keys}):
        content = quiz.content if isinstance(quiz.content, dict) else {}
        for question in content.get("questions", []):
            fingerprint = _fingerprint(question) if isinstance(question, dict) else None
            key = (quiz.topic_key, fingerprint) if fingerprint else None
            if key in wanted:
                created_at_by_question.setdefault(key, []).append(quiz.created_at)

    favorite_rows = connection.execute(
        sa.text("SELECT id, topic_key, fingerprint, created_at FROM favorite_items")
    )
    for row in favorite_rows:
        candidates = created_at_by_question.get((row.topic_key, row.fingerprint), [])
        earlier_generations = [created_at for created_at in candidates if created_at <= row.created_at]
        if earlier_generations:
            connection.execute(
                sa.text("UPDATE favorite_items SET question_created_at = :created_at WHERE id = :id"),
                {"created_at": max(earlier_generations), "id": row.id},
            )

    mistake_rows = connection.execute(
        sa.text(
            "SELECT DISTINCT ON (mi.id) mi.id, q.created_at "
            "FROM mistake_items mi "
            "JOIN mistake_answer_events e ON e.user_id = mi.user_id "
            "AND e.fingerprint = mi.fingerprint AND e.topic_key = mi.topic_key "
            "AND e.answered_at = mi.last_wrong_at "
            "JOIN attempts a ON a.id = e.attempt_id "
            "JOIN quizzes q ON q.id = a.quiz_id AND q.topic_key = mi.topic_key "
            "ORDER BY mi.id, q.created_at DESC"
        )
    )
    for row in mistake_rows:
        connection.execute(
            sa.text("UPDATE mistake_items SET question_created_at = :created_at WHERE id = :id"),
            {"created_at": row.created_at, "id": row.id},
        )


def downgrade() -> None:
    op.drop_column("favorite_items", "question_created_at")
    op.drop_column("mistake_items", "question_created_at")
