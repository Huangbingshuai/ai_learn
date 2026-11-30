from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.api.attempts import key_conflict
from app.api.dependencies import DB, CurrentUser, IdempotencyKey, digest
from app.api.errors import ApiError, ErrorView, not_found
from app.db import GenerationJob, KnowledgeDocument, Quiz, SavedTopic, User, utcnow
from app.domain.quizzes import GRAPH_RULES_VERSION, RAG_RULES_VERSION, WEBPAGE_RULES_VERSION
from app.domain.topics import (
    SAVED_SOURCE_MAX_AGE,
    normalize,
)
from app.quota import reserve_quota
from app.worker.ai import AIError
from app.worker.video_sources import (
    MAX_VIDEO_INPUT_LENGTH,
    MAX_VIDEO_PROMPT_LENGTH,
    classify_video_text,
)
from app.worker.webpage_sources import classify_webpage_text

router = APIRouter(
    responses={
        401: {"model": ErrorView},
        404: {"model": ErrorView},
        409: {"model": ErrorView},
        413: {"model": ErrorView},
        422: {"model": ErrorView},
        429: {"model": ErrorView},
        503: {"model": ErrorView},
    }
)


class GenerateQuiz(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    source: Literal["TOPIC", "RAG"] = "TOPIC"
    topic: str | None = Field(default=None, max_length=MAX_VIDEO_INPUT_LENGTH)
    topicKey: str | None = Field(default=None, pattern=r"^[a-z0-9_-]{1,64}$")
    documentId: UUID | None = None

    @model_validator(mode="after")
    def require_one_input(self):
        if self.documentId is not None:
            self.source = "RAG"
            if self.topicKey is not None:
                raise ValueError("RAG generation requires a document, not a saved topic")
            if self.topic == "":
                self.topic = None
            elif self.topic is not None and len(self.topic) > MAX_VIDEO_PROMPT_LENGTH:
                raise ValueError("The learning question must be 300 characters or fewer")
            elif self.topic is not None and len(self.topic) < 2:
                raise ValueError("Enter at least two characters")
            return self
        if (self.topic is None) == (self.topicKey is None):
            raise ValueError("Choose a saved topic or enter a topic")
        if self.topic is not None and len(self.topic) < 2:
            raise ValueError("Enter at least two characters")
        if (self.source == "RAG") != (self.documentId is not None):
            raise ValueError("RAG generation requires one ready document")
        if self.source == "RAG" and self.topicKey is not None:
            raise ValueError("RAG generation requires a question, not a saved topic")
        return self


class GenerationView(BaseModel):
    jobId: str
    status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "REJECTED"]
    topicTitle: str
    source: Literal["TOPIC", "RAG", "VIDEO", "WEBPAGE"] = "TOPIC"
    phase: (
        Literal[
            "RESOLVING_TOPIC",
            "READING_SOURCES",
            "RESOLVING_VIDEO",
            "READING_CAPTIONS",
            "TRANSCRIBING_AUDIO",
            "FETCHING_WEBPAGE",
            "EXTRACTING_WEBPAGE",
            "GENERATING",
            "VERIFYING",
            "REPAIRING",
            "PREPARING_ILLUSTRATIONS",
            "FINALIZING",
            "NO_QUIZ_ASSESSMENT",
        ]
        | None
    ) = None
    studyScope: Literal["FOCUSED", "WHOLE_DOCUMENT", "WHOLE_PAGE"] | None = None
    coverageProgress: dict[str, int] | None = None
    createdAt: datetime
    quizId: str | None = None
    quizExpiresAt: datetime | None = None
    error: ErrorView | None = None


def _job_statement(user_id: str):
    return (
        select(GenerationJob, Quiz)
        .outerjoin(Quiz, Quiz.job_id == GenerationJob.id)
        .where(
            GenerationJob.user_id == user_id,
            GenerationJob.source.in_(("TOPIC", "RAG", "VIDEO", "WEBPAGE")),
        )
    )


def _topic_title(key: str | None) -> str:
    return "学习主题"


def _job_view(job: GenerationJob, quiz: Quiz | None, request: Request) -> GenerationView:
    result = GenerationView(
        jobId=job.id,
        status=job.status,
        source=job.source if job.source in {"TOPIC", "RAG", "VIDEO", "WEBPAGE"} else "TOPIC",
        topicTitle=quiz.topic_title
        if quiz
        else (job.topic_title or job.topic_input or _topic_title(job.topic_key)),
        phase=job.phase,
        studyScope=(job.checkpoint or {}).get("webpage", {}).get("studyScope")
        if (job.checkpoint or {}).get("webpage", {}).get("studyScope") in {"FOCUSED", "WHOLE_PAGE"}
        else (job.checkpoint or {}).get("ragStudyScope")
        if (job.checkpoint or {}).get("ragStudyScope") in {"FOCUSED", "WHOLE_DOCUMENT"}
        else None,
        coverageProgress=(job.checkpoint or {}).get("ragCoverageProgress")
        if isinstance((job.checkpoint or {}).get("ragCoverageProgress"), dict)
        and isinstance(
            (job.checkpoint or {}).get("ragCoverageProgress", {}).get("completedBatches"), int
        )
        and isinstance(
            (job.checkpoint or {}).get("ragCoverageProgress", {}).get("totalBatches"), int
        )
        else None,
        createdAt=job.created_at,
    )
    now = utcnow()
    request_id = request.state.request_id
    if job.status in {"QUEUED", "RUNNING"} and job.expires_at <= now:
        result.status = "FAILED"
        result.phase = None
        result.error = ApiError(
            409, "PROVIDER_TIMEOUT", "生成超时了，可以重新生成或换个主题。", True
        ).view(request_id)
    elif job.status == "FAILED":
        result.error = ErrorView(
            code=job.error_code or "GENERATION_FAILED",
            message=job.error_message or "题组暂时没有生成。",
            requestId=request_id,
            retryable=job.error_retryable,
        )
    elif job.status == "REJECTED":
        result.phase = None
        result.error = ErrorView(
            code=job.error_code or "NON_LEARNING",
            message=job.error_message or "当前内容不适合生成练习，请输入一个学习主题或问题。",
            requestId=request_id,
            retryable=False,
        )
    elif job.status == "SUCCEEDED":
        if quiz is None or quiz.expires_at <= now:
            result.status = "FAILED"
            result.error = ApiError(409, "QUIZ_EXPIRED", "这组题已到期，请重新生成。", True).view(
                request_id
            )
        else:
            result.quizId = quiz.id
            result.quizExpiresAt = quiz.expires_at
    return result


@router.post("/generation-jobs", status_code=202)
def create_job(
    body: GenerateQuiz,
    db: DB,
    user_id: CurrentUser,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> GenerationView:
    normalized = normalize(body.topic) if body.topic else None
    if normalized is not None and not any(char.isalnum() for char in normalized):
        raise ApiError(422, "INVALID_INPUT", "请输入想学习的主题或问题。")
    video = None
    webpage = None
    source = body.source
    if body.documentId is None and body.topicKey is None and body.topic:
        try:
            video = classify_video_text(body.topic)
            if video is None:
                webpage = classify_webpage_text(body.topic)
        except AIError as error:
            raise ApiError(422, error.code, error.message, error.retryable) from error
        if video:
            source = "VIDEO"
        elif webpage:
            source = "WEBPAGE"
        elif len(body.topic) > MAX_VIDEO_PROMPT_LENGTH:
            raise ApiError(422, "INVALID_INPUT", "主题需要控制在 300 字以内。")
    if source == "VIDEO":
        platform, video_url, video_question = video or (None, None, None)
        if not video_url:
            raise ApiError(422, "INVALID_INPUT", "请提交有效的视频链接。")
        input_digest = digest(f"VIDEO|{platform}|{video_url}|{video_question}")
    elif source == "WEBPAGE":
        webpage_url, webpage_question = webpage or (None, None)
        if not webpage_url:
            raise ApiError(422, "INVALID_INPUT", "请提交有效的网页链接。")
        webpage_scope = "FOCUSED" if webpage_question else "WHOLE_PAGE"
        input_digest = digest(
            f"WEBPAGE|{webpage_url}|{webpage_scope}|{webpage_question or ''}"
        )
    else:
        input_digest = (
            digest(f"RAG|{body.documentId}|{normalized}")
            if source == "RAG"
            else digest(normalized if normalized is not None else f"saved:{body.topicKey}")
        )
    same_job = (
        select(GenerationJob, Quiz)
        .outerjoin(Quiz, Quiz.job_id == GenerationJob.id)
        .where(
            GenerationJob.user_id == user_id,
            GenerationJob.source == source,
            GenerationJob.idempotency_key == idempotency_key,
        )
    )
    settings = request.app.state.settings

    with db.begin():
        # Serialize generation creation per account; a second device sees the first job.
        db.scalar(select(User).where(User.id == user_id).with_for_update())
        prior = db.execute(same_job).one_or_none()
        if prior is not None:
            if prior[0].input_digest != input_digest:
                raise key_conflict()
            return _job_view(*prior, request)

        now = utcnow()
        in_progress = db.scalar(
            select(GenerationJob)
            .where(
                GenerationJob.user_id == user_id,
                GenerationJob.source.in_(("TOPIC", "RAG", "VIDEO", "WEBPAGE")),
                GenerationJob.status.in_(("QUEUED", "RUNNING")),
                GenerationJob.expires_at > now,
            )
            .order_by(GenerationJob.created_at.desc())
            .limit(1)
        )
        if in_progress is not None:
            raise ApiError(409, "GENERATION_IN_PROGRESS", "已有一组题目正在生成。")

        saved = None
        if body.topicKey:
            if source != "TOPIC":
                raise ApiError(422, "INVALID_INPUT", "知识库出题请引用一份可用资料。")
            saved = db.get(SavedTopic, (user_id, body.topicKey))
            if saved is None:
                raise not_found()
        topic_key = saved.topic_key if saved else None
        topic_title = saved.title if saved else None
        topic_input = body.topic
        topic_version = None
        checkpoint = None
        if saved:
            reusable = now - saved.evidence_at <= SAVED_SOURCE_MAX_AGE
            reusable = reusable and (saved.retrieval_plan or {}).get("freshness") == "stable"
            if reusable:
                checkpoint = {
                    "topic": {
                        "topicKey": saved.topic_key,
                        "title": saved.title,
                        "originalInput": saved.original_input,
                        "scope": saved.scope,
                        "evidence": saved.evidence,
                        "version": "web-v1",
                        "evidenceAt": saved.evidence_at.isoformat(),
                    }
                }
                checkpoint["topic"]["retrievalPlan"] = saved.retrieval_plan
                topic_input = None
            else:
                checkpoint = {"savedScope": saved.scope}
                topic_input = saved.original_input or saved.title[:80]
        source_document = None
        if source == "RAG":
            source_document = db.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.id == str(body.documentId),
                    KnowledgeDocument.user_id == user_id,
                )
            )
            if source_document is None:
                raise not_found()
            if source_document.status != "READY":
                raise ApiError(
                    409, "DOCUMENT_NOT_READY", "所选资料仍在处理中，请完成后再生成。", True
                )
            topic_title = source_document.filename[:100]
        if source == "VIDEO":
            platform, video_url, video_question = video
            topic_input = video_question or None
            topic_title = {
                "BILIBILI": "哔哩哔哩视频",
                "DOUYIN": "抖音视频",
                "KUAISHOU": "快手视频",
                "XIAOHONGSHU": "小红书视频",
            }[platform]
            checkpoint = {
                "inputSource": "video_url",
                "routeSource": "VIDEO",
                "video": {
                    "platform": platform,
                    "url": video_url,
                    "question": video_question,
                    "extractorVersion": "yt-dlp",
                },
            }
        if source == "WEBPAGE":
            webpage_url, webpage_question = webpage
            topic_input = webpage_question or None
            topic_title = "网页内容"
            checkpoint = {
                "inputSource": "webpage_url",
                "routeSource": "WEBPAGE",
                "webpage": {
                    "url": webpage_url,
                    "question": webpage_question,
                    "studyScope": "FOCUSED" if webpage_question else "WHOLE_PAGE",
                },
            }
        checkpoint = {
            **(checkpoint or {}),
            "inputSource": "saved_topic"
            if saved
            else (
                "video_url"
                if source == "VIDEO"
                else "webpage_url"
                if source == "WEBPAGE"
                else "question"
            ),
        }
        if source_document is not None:
            checkpoint.update(ragDocumentId=source_document.id, routeSource="RAG")
        try:
            model_policy = settings.quiz_model_policy()
        except ValueError:
            raise ApiError(
                503, "MODEL_CONFIGURATION_INVALID", "生成服务暂时不可用，请稍后重试。", True
            ) from None
        job_id = db.scalar(
            insert(GenerationJob)
            .values(
                user_id=user_id,
                source=source,
                topic_key=topic_key,
                topic_version=topic_version,
                source_document_id=source_document.id if source_document else None,
                topic_title=topic_title,
                topic_input=topic_input,
                checkpoint=checkpoint,
                input_digest=input_digest,
                idempotency_key=idempotency_key,
                status="QUEUED",
                phase=None,
                next_run_at=now,
                created_at=now,
                expires_at=now + timedelta(minutes=settings.job_minutes),
                model_name=settings.ai_model,
                model_policy=model_policy,
                rules_version=(
                    RAG_RULES_VERSION
                    if source == "RAG"
                    else "video-v1"
                    if source == "VIDEO"
                    else WEBPAGE_RULES_VERSION
                    if source == "WEBPAGE"
                    else GRAPH_RULES_VERSION
                ),
            )
            .on_conflict_do_nothing(constraint="uq_generation_idempotency")
            .returning(GenerationJob.id)
        )
        if job_id is None:
            job, quiz = db.execute(same_job).one()
            if job.input_digest != input_digest:
                raise key_conflict()
            return _job_view(job, quiz, request)

        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        reserve_quota(db, "generation:global", start, end, settings.global_daily_generation_limit)
        reserve_quota(
            db, f"generation:user:{user_id}", start, end, settings.user_daily_generation_limit
        )
        return _job_view(db.get(GenerationJob, job_id), None, request)


@router.get("/generation-jobs/current")
def current_job(db: DB, user_id: CurrentUser, request: Request) -> GenerationView | None:
    now = utcnow()
    result = db.execute(
        _job_statement(user_id)
        .where(
            or_(
                and_(
                    GenerationJob.status.in_(("QUEUED", "RUNNING")), GenerationJob.expires_at > now
                ),
                and_(GenerationJob.status == "SUCCEEDED", Quiz.expires_at > now),
                and_(
                    GenerationJob.status == "FAILED",
                    GenerationJob.created_at > now - timedelta(hours=24),
                ),
                and_(
                    GenerationJob.status == "REJECTED",
                    GenerationJob.created_at > now - timedelta(hours=24),
                ),
            )
        )
        .order_by(
            (GenerationJob.status.in_(("QUEUED", "RUNNING"))).desc(),
            GenerationJob.created_at.desc(),
        )
        .limit(1)
    ).one_or_none()
    return _job_view(*result, request) if result else None


@router.get("/generation-jobs/{job_id}")
def read_job(job_id: UUID, db: DB, user_id: CurrentUser, request: Request) -> GenerationView:
    result = db.execute(
        _job_statement(user_id).where(GenerationJob.id == str(job_id))
    ).one_or_none()
    if result is None:
        raise not_found()
    return _job_view(*result, request)
