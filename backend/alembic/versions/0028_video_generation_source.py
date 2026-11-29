"""Allow durable video-sourced generation jobs."""

from alembic import op

revision = "0028_video_generation_source"
down_revision = "0027_question_creation_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG', 'VIDEO')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG')",
    )
