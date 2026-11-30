"""Persist document-owned image references for knowledge previews."""

import sqlalchemy as sa

from alembic import op

revision = "0033_knowledge_doc_images"
down_revision = "0032_webpage_topics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_document_images",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "document_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_documents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_reference", sa.String(1024), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "document_id", "source_reference", name="uq_knowledge_document_image_reference"
        ),
    )
    op.create_index(
        "ix_knowledge_document_images_owner_document",
        "knowledge_document_images",
        ["user_id", "document_id"],
    )
    op.create_index(
        "ix_knowledge_document_images_document", "knowledge_document_images", ["document_id"]
    )

def downgrade() -> None:
    op.drop_table("knowledge_document_images")
