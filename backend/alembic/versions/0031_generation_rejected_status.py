"""Allow rejected generation jobs as a content outcome."""

from alembic import op

revision = "0031_generation_rejected_status"
down_revision = "0030_webpage_generation_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_generation_status", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_status",
        "generation_jobs",
        "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'REJECTED')",
    )


def downgrade() -> None:
    # Keep the expanded constraint so existing REJECTED rows remain valid on rollback.
    pass
