from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    create_engine,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("app_id", "openid", name="uq_users_wechat_identity"),)

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    app_id: Mapped[str] = mapped_column(String(80))
    openid: Mapped[str] = mapped_column(String(128))
    nickname: Mapped[str | None] = mapped_column(String(30))
    coin_balance: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    equipped_outfit: Mapped[str | None] = mapped_column(String(64))
    equipped_background: Mapped[str | None] = mapped_column(String(64))


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'EXTRACTING', 'CHUNKING', 'EMBEDDING', 'READY', 'FAILED')",
            name="ck_knowledge_document_status",
        ),
        Index("ix_knowledge_documents_owner_recent", "user_id", text("created_at DESC")),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED")
    extracted_text: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeDocumentImage(Base):
    """Private image assets referenced by a knowledge document's source content."""

    __tablename__ = "knowledge_document_images"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "source_reference", name="uq_knowledge_document_image_reference"
        ),
        Index("ix_knowledge_document_images_owner_document", "user_id", "document_id"),
        Index("ix_knowledge_document_images_document", "document_id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(1024), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    media_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class KnowledgeDocumentImageCaption(Base):
    """Private semantic captions used only to rebuild the document's text index."""

    __tablename__ = "knowledge_document_image_captions"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "source_reference", name="uq_knowledge_document_image_caption_reference"
        ),
        Index("ix_knowledge_document_image_captions_owner_document", "user_id", "document_id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(1024), nullable=False)
    image_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DocumentProcessingJob(Base):
    __tablename__ = "document_processing_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')",
            name="ck_document_processing_job_status",
        ),
        Index("ix_document_processing_dispatch", "status", "next_run_at", "created_at"),
        Index("ix_document_processing_lease", "status", "lease_until"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="QUEUED")
    stage: Mapped[str | None] = mapped_column(String(16))
    processed_units: Mapped[int] = mapped_column(Integer, default=0)
    total_units: Mapped[int | None] = mapped_column(Integer)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    error_code: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_knowledge_chunk_position"),
        Index("ix_knowledge_chunks_document", "document_id", "chunk_index"),
        Index("ix_knowledge_chunks_owner_document", "user_id", "document_id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(120))
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1024), nullable=True)


class OwnedOutfit(Base):
    __tablename__ = "owned_outfits"
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OutfitRedemption(Base):
    __tablename__ = "outfit_redemptions"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_outfit_redemption_key"),
    )
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(String(64))
    item_name: Mapped[str] = mapped_column(String(80))
    price: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OwnedBackground(Base):
    __tablename__ = "owned_backgrounds"
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BackgroundRedemption(Base):
    __tablename__ = "background_redemptions"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_background_redemption_key"),
    )
    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(String(64))
    item_name: Mapped[str] = mapped_column(String(80))
    price: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CoinSettlement(Base):
    __tablename__ = "coin_settlements"
    __table_args__ = (
        UniqueConstraint("user_id", "question_fingerprint", name="uq_coin_user_question"),
        CheckConstraint("coin_delta BETWEEN -5 AND 10", name="ck_coin_delta"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    question_fingerprint: Mapped[str] = mapped_column(String(64))
    is_correct: Mapped[bool] = mapped_column(Boolean)
    coin_delta: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CoinLedgerEntry(Base):
    __tablename__ = "coin_ledger_entries"
    __table_args__ = (
        UniqueConstraint("user_id", "source_type", "source_id", name="uq_coin_ledger_source"),
        CheckConstraint("coin_delta <> 0", name="ck_coin_ledger_nonzero_delta"),
        CheckConstraint("category IN ('GAIN', 'SPEND')", name="ck_coin_ledger_category"),
        Index("ix_coin_ledger_user_created", "user_id", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source_type: Mapped[str] = mapped_column(String(24))
    source_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    category: Mapped[str] = mapped_column(String(8))
    entry_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(80))
    description: Mapped[str | None] = mapped_column(String(300))
    coin_delta: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MistakeStatus(StrEnum):
    TO_REVIEW = "TO_REVIEW"
    MASTERED = "MASTERED"


class FavoriteItem(Base):
    __tablename__ = "favorite_items"
    __table_args__ = (
        UniqueConstraint("user_id", "fingerprint", name="uq_favorite_user_fingerprint"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    question_snapshot: Mapped[dict] = mapped_column(JSONB)
    evidence: Mapped[list] = mapped_column(JSONB)
    topic_key: Mapped[str] = mapped_column(String(64))
    topic_title: Mapped[str] = mapped_column(String(100))
    question_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MistakeItem(Base):
    __tablename__ = "mistake_items"
    __table_args__ = (
        UniqueConstraint("user_id", "fingerprint", name="uq_mistake_user_fingerprint"),
        CheckConstraint("wrong_count > 0", name="ck_mistake_wrong_count"),
        CheckConstraint("status IN ('TO_REVIEW', 'MASTERED')", name="ck_mistake_status"),
        Index(
            "ix_mistakes_user_recent",
            "user_id",
            text("last_wrong_at DESC"),
            text("fingerprint DESC"),
        ),
        Index("ix_mistakes_user_status", "user_id", "status"),
        Index("ix_mistakes_user_topic", "user_id", "topic_key"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    question_snapshot: Mapped[dict] = mapped_column(JSONB)
    latest_receipt: Mapped[dict] = mapped_column(JSONB)
    topic_key: Mapped[str] = mapped_column(String(64))
    topic_title: Mapped[str] = mapped_column(String(100))
    wrong_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    first_wrong_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_wrong_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    question_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(12), default=MistakeStatus.TO_REVIEW.value, server_default="TO_REVIEW"
    )
    mastered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MistakeAnswerEvent(Base):
    __tablename__ = "mistake_answer_events"
    __table_args__ = (
        UniqueConstraint("user_id", "attempt_id", "question_id", name="uq_mistake_answer_event"),
        Index("ix_mistake_events_user_fingerprint", "user_id", "fingerprint"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    attempt_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    question_id: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    question_snapshot: Mapped[dict] = mapped_column(JSONB)
    receipt_snapshot: Mapped[dict] = mapped_column(JSONB)
    topic_key: Mapped[str] = mapped_column(String(64))
    topic_title: Mapped[str] = mapped_column(String(100))
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class RateLimit(Base):
    __tablename__ = "rate_limits"
    __table_args__ = (Index("ix_rate_limits_expires_at", "expires_at"),)

    key: Mapped[str] = mapped_column(String(180), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def make_session_factory(database_url: str) -> sessionmaker:
    engine = create_engine(database_url, pool_pre_ping=True, hide_parameters=True)
    return sessionmaker(engine, expire_on_commit=False)


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "idempotency_key", name="uq_generation_idempotency"),
        CheckConstraint(
            "source IN ('TOPIC', 'FIXED', 'PRACTICE', 'RAG', 'VIDEO', 'WEBPAGE')",
            name="ck_generation_source",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'REJECTED')",
            name="ck_generation_status",
        ),
        Index("ix_generation_dispatch", "status", "next_run_at", "created_at"),
        Index("ix_generation_lease", "status", "lease_until"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(10))
    topic_key: Mapped[str | None] = mapped_column(String(64))
    topic_version: Mapped[str | None] = mapped_column(String(32))
    source_document_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="SET NULL")
    )
    topic_input: Mapped[str | None] = mapped_column(String(300))
    topic_title: Mapped[str | None] = mapped_column(String(100))
    search_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    input_digest: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(12))
    phase: Mapped[str | None] = mapped_column(String(24))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    call_count: Mapped[int] = mapped_column(Integer, default=0)
    lease_count: Mapped[int] = mapped_column(Integer, default=0)
    repaired: Mapped[bool] = mapped_column(Boolean, default=False)
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    review_diagnostics: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    search_summary: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    model_policy: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(String(512))
    error_retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    model_name: Mapped[str] = mapped_column(String(128))
    rules_version: Mapped[str] = mapped_column(String(32))


class GenerationModelCall(Base):
    __tablename__ = "generation_model_calls"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("generation_jobs.id", ondelete="CASCADE"), index=True
    )
    call_number: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (UniqueConstraint("job_id", "call_number", name="uq_generation_model_call"),)


class Quiz(Base):
    __tablename__ = "quizzes"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("generation_jobs.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    topic_key: Mapped[str] = mapped_column(String(64))
    topic_title: Mapped[str] = mapped_column(String(100))
    content: Mapped[dict] = mapped_column(JSONB)
    evidence: Mapped[list] = mapped_column(JSONB)
    ai_generated: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    rules_version: Mapped[str] = mapped_column(String(32))


class SavedTopic(Base):
    __tablename__ = "saved_topics"
    __table_args__ = (Index("ix_saved_topics_recent", "user_id", "updated_at", "topic_key"),)

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    topic_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    original_input: Mapped[str | None] = mapped_column(String(300))
    scope: Mapped[str] = mapped_column(String(240))
    evidence: Mapped[list] = mapped_column(JSONB)
    retrieval_plan: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    evidence_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Attempt(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_attempt_start_key"),
        CheckConstraint("status IN ('ACTIVE', 'PASSED', 'ABANDONED')", name="ck_attempt_status"),
        CheckConstraint(
            "correct_count BETWEEN 0 AND answered_count AND answered_count BETWEEN 0 AND 24",
            name="ck_attempt_progress",
        ),
        CheckConstraint("purpose IN ('LEARNING', 'PRACTICE')", name="ck_attempt_purpose"),
        Index("ix_attempts_quiz_status", "quiz_id", "status"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    quiz_id: Mapped[str] = mapped_column(ForeignKey("quizzes.id", ondelete="CASCADE"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    answered_count: Mapped[int] = mapped_column(Integer, default=0)
    correct_count: Mapped[int] = mapped_column(Integer, default=0)
    draft_option_ids: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    draft_answers: Mapped[dict[str, list[str]]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    purpose: Mapped[str] = mapped_column(String(12), default="LEARNING", server_default="LEARNING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rules_version: Mapped[str] = mapped_column(String(32))


class AttemptAnswer(Base):
    __tablename__ = "attempt_answers"
    __table_args__ = (
        UniqueConstraint("attempt_id", "question_index", name="uq_attempt_answer_index"),
    )

    attempt_id: Mapped[str] = mapped_column(
        ForeignKey("attempts.id", ondelete="CASCADE"), primary_key=True
    )
    question_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    question_index: Mapped[int] = mapped_column(Integer)
    receipt: Mapped[dict] = mapped_column(JSONB)


class Record(Base):
    __tablename__ = "records"
    __table_args__ = (Index("ix_records_history", "user_id", "completed_at", "id"),)

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    attempt_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), unique=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    topic_title: Mapped[str] = mapped_column(String(100))
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_questions: Mapped[int] = mapped_column(Integer)
    correct_count: Mapped[int] = mapped_column(Integer)
    takeaways: Mapped[list] = mapped_column(JSONB)
    takeaway_evidence: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    answers: Mapped[list] = mapped_column(JSONB)


class RecordSummary(Base):
    __tablename__ = "record_ai_summaries"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')", name="ck_summary_status"
        ),
        Index("ix_summary_dispatch", "status", "next_run_at", "created_at"),
        Index("ix_summary_lease", "status", "lease_until"),
    )

    record_id: Mapped[str] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(12))
    content: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    call_count: Mapped[int] = mapped_column(Integer, default=0)
    lease_count: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(48))
    error_message: Mapped[str | None] = mapped_column(String(512))
    error_retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    model_name: Mapped[str] = mapped_column(String(128))
    rules_version: Mapped[str] = mapped_column(String(32))
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    retry_key: Mapped[str | None] = mapped_column(String(128))
    retry_keys: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))

    @property
    def pending_manual_retry(self) -> bool:
        return self.retry_key is not None and self.retry_count == 0
