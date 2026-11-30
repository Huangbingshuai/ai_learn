"""Add a dedicated RAG source to generation jobs."""

import sqlalchemy as sa

from alembic import op

revision = "0023_rag_generation_source"
down_revision = "0022_knowledge_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generation_jobs", sa.Column("source_document_id", sa.Uuid(as_uuid=False), nullable=True)
    )
    op.create_foreign_key(
        "fk_generation_source_document",
        "generation_jobs",
        "knowledge_documents",
        ["source_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_generation_source", "generation_jobs", type_="check")
    op.create_check_constraint(
        "ck_generation_source",
        "generation_jobs",
        "source IN ('TOPIC', 'FIXED', 'PRACTICE')",
    )
    op.drop_constraint("fk_generation_source_document", "generation_jobs", type_="foreignkey")
    op.drop_column("generation_jobs", "source_document_id")
