"""Persist per-job model policies and model call accounting."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0017_generation_model_policy"
down_revision = "0016_saved_topic_retrieval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("generation_jobs", sa.Column("model_policy", postgresql.JSONB(), nullable=True))
    op.create_table(
        "generation_model_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(),
            sa.ForeignKey("generation_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("call_number", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.UniqueConstraint("job_id", "call_number", name="uq_generation_model_call"),
    )
    op.create_index("ix_generation_model_calls_job_id", "generation_model_calls", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_generation_model_calls_job_id", table_name="generation_model_calls")
    op.drop_table("generation_model_calls")
    op.drop_column("generation_jobs", "model_policy")
