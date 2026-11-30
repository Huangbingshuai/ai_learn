"""Allow up to 300 characters for quiz topic input."""

from alembic import op
import sqlalchemy as sa

revision = "0029_topic_input_300_chars"
down_revision = "0028_video_generation_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("generation_jobs") as batch_op:
        batch_op.alter_column(
            "topic_input",
            existing_type=sa.String(length=80),
            type_=sa.String(length=300),
            existing_nullable=True,
        )
    with op.batch_alter_table("saved_topics") as batch_op:
        batch_op.alter_column(
            "original_input",
            existing_type=sa.String(length=80),
            type_=sa.String(length=300),
            existing_nullable=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("saved_topics") as batch_op:
        batch_op.alter_column(
            "original_input",
            existing_type=sa.String(length=300),
            type_=sa.String(length=80),
            existing_nullable=True,
        )
    with op.batch_alter_table("generation_jobs") as batch_op:
        batch_op.alter_column(
            "topic_input",
            existing_type=sa.String(length=300),
            type_=sa.String(length=80),
            existing_nullable=True,
        )
