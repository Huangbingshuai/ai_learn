"""Allow durable ingestion jobs to resume unembedded chunk batches."""

from pgvector.sqlalchemy import Vector

from alembic import op

revision = "0024_resume_doc_embeddings"
down_revision = "0023_rag_generation_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("knowledge_chunks", "embedding", existing_type=Vector(1024), nullable=True)
    op.create_unique_constraint(
        "uq_knowledge_chunk_position", "knowledge_chunks", ["document_id", "chunk_index"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_knowledge_chunk_position", "knowledge_chunks", type_="unique")
    op.execute("DELETE FROM knowledge_chunks WHERE embedding IS NULL")
    op.alter_column("knowledge_chunks", "embedding", existing_type=Vector(1024), nullable=False)
