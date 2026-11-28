"""Index knowledge chunks by owning user."""

from alembic import op

revision = "0025_chunk_user_idx"
down_revision = "0024_resume_doc_embeddings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_knowledge_chunks_user_id", "knowledge_chunks", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_user_id", table_name="knowledge_chunks")
