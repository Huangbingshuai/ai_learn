"""Allow durable webpage-sourced generation jobs."""

from alembic import op

revision = "0030_webpage_generation_source"
down_revision = "0029_topic_input_300_chars"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG', 'VIDEO', 'WEBPAGE')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG', 'VIDEO')",
    )
