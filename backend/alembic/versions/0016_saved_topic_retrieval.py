"""Store the retrieval plan used to verify whether evidence can be reused."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0016_saved_topic_retrieval"
down_revision = "0015_favorites"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "saved_topics", sa.Column("retrieval_plan", postgresql.JSONB(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("saved_topics", "retrieval_plan")
