"""Persist contextual image captions for idempotent document indexing."""

import sqlalchemy as sa

from alembic import op

revision = "0035_knowledge_image_captions"
down_revision = "0034_attempt_question_navigation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_document_image_captions",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "document_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_reference", sa.String(1024), nullable=False),
        sa.Column("image_sha256", sa.String(64), nullable=False),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "document_id",
            "source_reference",
            name="uq_knowledge_document_image_caption_reference",
        ),
    )
    op.create_index(
        "ix_knowledge_document_image_captions_owner_document",
        "knowledge_document_image_captions",
        ["user_id", "document_id"],
    )


def downgrade() -> None:
    op.drop_table("knowledge_document_image_captions")
