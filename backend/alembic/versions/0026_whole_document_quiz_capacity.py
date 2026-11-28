"""Allow attempts to track whole-document quizzes with up to 24 questions."""

from alembic import op

revision = "0026_whole_doc_quiz_capacity"
down_revision = "0025_chunk_user_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_attempt_progress", "attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_progress",
        "attempts",
        "correct_count BETWEEN 0 AND answered_count AND answered_count BETWEEN 0 AND 24",
    )


def downgrade() -> None:
    op.drop_constraint("ck_attempt_progress", "attempts", type_="check")
    op.create_check_constraint(
        "ck_attempt_progress",
        "attempts",
        "correct_count BETWEEN 0 AND answered_count AND answered_count BETWEEN 0 AND 20",
    )
