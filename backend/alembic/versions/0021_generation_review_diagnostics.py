"""Keep bounded private per-question review diagnostics for generation jobs."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0021_review_diagnostics"
down_revision = "0020_shop_backgrounds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generation_jobs",
        sa.Column("review_diagnostics", postgresql.JSONB(none_as_null=True), nullable=True),
    )
    op.add_column(
        "generation_jobs",
        sa.Column("search_summary", postgresql.JSONB(none_as_null=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("generation_jobs", "search_summary")
    op.drop_column("generation_jobs", "review_diagnostics")
