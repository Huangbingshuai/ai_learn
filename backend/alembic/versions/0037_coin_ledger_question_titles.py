"""Backfill question names into answer coin ledger entries."""

import sqlalchemy as sa

from alembic import op
from app.domain.questions import question_fingerprint

revision = "0037_coin_ledger_question_titles"
down_revision = "0036_coin_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    settlements = connection.execute(
        sa.text("""
            SELECT id, user_id, question_fingerprint
            FROM coin_settlements
        """)
    ).mappings()
    settlement_ids = {
        (row["user_id"], row["question_fingerprint"]): row["id"] for row in settlements
    }
    answer_receipt_result = connection.execution_options(stream_results=True).execute(
        sa.text("""
            SELECT attempts.user_id, attempt_answers.receipt
            FROM attempt_answers
            JOIN attempts ON attempts.id = attempt_answers.attempt_id
            WHERE attempts.user_id IN (SELECT DISTINCT user_id FROM coin_settlements)
        """)
    )

    updates: list[dict[str, str]] = []
    update_statement = sa.text("""
        UPDATE coin_ledger_entries
        SET description = :description
        WHERE source_type = 'ANSWER' AND source_id = :source_id
          AND description IS NULL
    """)
    try:
        for row in answer_receipt_result.mappings():
            question = (row["receipt"] or {}).get("question")
            if not isinstance(question, dict) or not isinstance(question.get("stem"), str):
                continue
            try:
                fingerprint = question_fingerprint(question)
            except (KeyError, TypeError):
                continue
            source_id = settlement_ids.get((row["user_id"], fingerprint))
            if source_id is None:
                continue
            updates.append({"source_id": source_id, "description": question["stem"][:300]})
            if len(updates) >= 500:
                connection.execution_options(stream_results=False).execute(update_statement, updates)
                updates.clear()
        if updates:
            connection.execution_options(stream_results=False).execute(update_statement, updates)
    finally:
        answer_receipt_result.close()
        connection.execution_options(stream_results=False)


def downgrade() -> None:
    # Question names were added to nullable descriptions; preserve the recovered data.
    pass
