"""PostgreSQL task leases and durable model call budgets."""

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic

from langsmith import tracing_context
from pydantic import ValidationError
from sqlalchemy import and_, delete, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import (
    Attempt,
    GenerationJob,
    GenerationModelCall,
    KnowledgeDocument,
    KnowledgeDocumentImage,
    KnowledgeDocumentImageCaption,
    Quiz,
    RateLimit,
    Record,
    RecordSummary,
    SavedTopic,
    SessionRow,
    new_id,
    utcnow,
)
from app.domain.quizzes import (
    GRAPH_RULES_VERSION,
    RAG_RULES_VERSION,
    TOTAL_QUESTIONS,
    WEBPAGE_RULES_VERSION,
    validate_quiz,
)
from app.domain.summaries import validate_summary
from app.domain.topics import generation_topic_key, normalize
from app.quota import QuotaReached, reserve_summary_quota
from app.worker.ai import AIError, ChatAI, DeepSeekAI, QwenAI, take_model_usage
from app.worker.no_quiz_workflow import (
    NO_QUIZ_ASSESSMENT_GRAPH,
    NoQuizContext,
    deterministic_assessment,
)
from app.worker.rag_workflow import RAG_GENERATION_GRAPH, RAGContext
from app.worker.retrieval import CURRENT_HINT, search_terms
from app.worker.search import SearchError, TavilySearch
from app.worker.video_workflow import VIDEO_GENERATION_GRAPH, VideoContext
from app.worker.workflow import GENERATION_GRAPH, GenerationContext

logger = logging.getLogger(__name__)

Task = GenerationJob | RecordSummary
TaskType = type[GenerationJob] | type[RecordSummary]


@dataclass(frozen=True)
class _Claim:
    kind: TaskType
    row_id: str
    token: str


class _LeaseLost(Exception):
    pass


def _quality_error() -> AIError:
    return AIError("GENERATION_QUALITY_FAILED", "题组未通过质量校验，请重新生成或更换主题。", True)


def _deadline_error() -> AIError:
    return AIError("PROVIDER_TIMEOUT", "任务处理超时。", True)


def _issue_label(location: tuple[int | str, ...], raw: dict) -> str:
    if not location:
        return "题组"
    if location[0] == "questions" and len(location) > 1 and isinstance(location[1], int):
        questions = raw.get("questions") if isinstance(raw, dict) else None
        if isinstance(questions, list) and 0 <= location[1] < len(questions):
            question = questions[location[1]]
            if isinstance(question, dict) and isinstance(question.get("questionId"), str):
                return question["questionId"]
        return f"questions.{location[1]}"
    if location[0] == "takeaways":
        return "知识要点"
    if location[0] == "title":
        return "标题"
    return ".".join(map(str, location))


def _validation_issues(error: ValueError, raw: dict) -> list[str]:
    if isinstance(error, ValidationError):
        return [
            f"{_issue_label(item['loc'], raw)}: {item['msg']}"
            for item in error.errors(include_url=False, include_context=False, include_input=False)
        ]
    return [str(error)[:300] or "题组结构无效"]


def _clear_lease(row: Task) -> None:
    row.lease_token = None
    row.lease_until = None
    if isinstance(row, GenerationJob):
        row.phase = None
        if row.status in {"SUCCEEDED", "FAILED", "REJECTED"}:
            checkpoint = row.checkpoint or {}
            batches = list(checkpoint.get("searchBatches", {}).values())
            if batches:
                row.search_summary = {
                    "batchCount": len(batches),
                    "attemptCount": sum(int(item.get("attempts", 0)) for item in batches),
                    "successfulQueryCount": sum(len(item.get("results", {})) for item in batches),
                    "failedQueryCount": sum(len(item.get("errors", {})) for item in batches),
                    "extractSuccessCount": sum(
                        sum(item.get("success_counts", {}).values()) for item in batches
                    ),
                    "reservedCredits": sum(
                        int(reservation.get("credits", 0))
                        for item in batches
                        for reservation in item.get("reservations", [])
                    ),
                }
            row.checkpoint = None
            row.topic_input = None


def _set_review_dispositions(row: GenerationJob, accepted_questions: list[dict]) -> None:
    accepted = {item["questionId"]: item for item in accepted_questions}
    rounds = deepcopy(row.review_diagnostics or [])
    for review_round in rounds:
        for finding in review_round.get("findings", []):
            question_id = finding.get("questionId")
            published = accepted.get(question_id)
            if published is None:
                finding["disposition"] = "rejected"
            elif published.get("stem") != finding.get("stem"):
                finding["disposition"] = "replaced"
            else:
                finding["disposition"] = "repaired"
    row.review_diagnostics = rounds


def _succeed(row: Task) -> None:
    row.status = "SUCCEEDED"
    row.error_code = None
    row.error_message = None
    row.error_retryable = False
    _clear_lease(row)


class Worker:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        ai: ChatAI,
        search: TavilySearch | None = None,
    ):
        self.settings = settings
        self.sessions = sessions
        self.ai = ai
        self._stage_clients: dict[tuple[str, str, float], ChatAI] = {}
        self.search = search or TavilySearch(
            settings.tavily_api_key.get_secret_value(), settings.search_timeout
        )
        self.lease_duration = timedelta(
            seconds=max(settings.model_timeout, 2 * settings.search_timeout)
            + max(10, 2 * settings.worker_poll_seconds)
        )
        self._next_kind: TaskType = GenerationJob

    def process_once(self) -> bool:
        """Process one due task, returning whether any task was claimed."""
        preferred = self._next_kind
        other = RecordSummary if preferred is GenerationJob else GenerationJob
        claim = self._claim(preferred) or self._claim(other)
        if claim is None:
            return False
        self._next_kind = RecordSummary if claim.kind is GenerationJob else GenerationJob

        try:
            if claim.kind is GenerationJob:
                self._generate(claim)
            else:
                self._summarize(claim)
        except _LeaseLost:
            logger.info("Worker discarded expired lease task=%s", claim.row_id)
        except AIError as error:
            self._handle_error(claim, error)
        except SQLAlchemyError:
            raise
        except Exception as error:
            logger.exception(
                "Worker task failed task=%s exception_type=%s", claim.row_id, type(error).__name__
            )
            self._handle_error(claim, AIError("WORKER_ERROR", "任务暂时无法处理。", False))
        return True

    def _claim(self, kind: TaskType) -> _Claim | None:
        now = utcnow()
        with self.sessions.begin() as session:
            row = session.scalar(
                select(kind)
                .where(
                    kind.expires_at > now,
                    or_(
                        and_(kind.status == "QUEUED", kind.next_run_at <= now),
                        and_(
                            kind.status == "RUNNING",
                            or_(kind.lease_until.is_(None), kind.lease_until <= now),
                        ),
                    ),
                )
                .order_by(kind.next_run_at, kind.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None:
                return None
            unpaid_retry = isinstance(row, RecordSummary) and row.pending_manual_retry
            if (
                row.status == "RUNNING"
                and not unpaid_retry
                and row.call_count < self._call_limit(row)
            ):
                row.call_count += 1
            row.status = "RUNNING"
            row.lease_count += 1
            row.lease_token = new_id()
            row.lease_until = min(now + self.lease_duration, row.expires_at)
            if isinstance(row, GenerationJob):
                row.phase = None
                return _Claim(kind, row.id, row.lease_token)
            return _Claim(kind, row.record_id, row.lease_token)

    def _call_limit(self, row: Task) -> int:
        if isinstance(row, GenerationJob):
            assessment_slot = 1
            if (
                row.source == "RAG"
                and (row.checkpoint or {}).get("ragStudyScope") == "WHOLE_DOCUMENT"
            ):
                return self.settings.max_rag_document_calls + assessment_slot
            return self.settings.max_generation_calls + assessment_slot
        keep_manual_slot = row.retry_count == 0 and not row.pending_manual_retry
        return self.settings.max_summary_calls - int(keep_manual_slot)

    def _owned(self, session: Session, claim: _Claim, *, lock: bool = False) -> Task:
        row = session.get(claim.kind, claim.row_id, with_for_update=lock)
        now = utcnow()
        if (
            row is None
            or row.status != "RUNNING"
            or row.lease_token != claim.token
            or row.lease_until is None
            or row.lease_until <= now
            or row.expires_at <= now
        ):
            raise _LeaseLost()
        return row

    def _model_call(
        self,
        claim: _Claim,
        operation: Callable[..., dict],
        *args: object,
        slots_needed: int = 1,
        repair: bool = False,
        phase: str = "GENERATING",
        operation_kwargs: dict | None = None,
    ) -> dict:
        stage = self._stage_for(operation)
        selected = self.ai
        call_number = None
        started_at = utcnow()
        started_clock = monotonic()
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            if self._call_limit(row) - row.call_count < slots_needed:
                if isinstance(row, GenerationJob):
                    raise _quality_error()
                error_code = row.error_code or "PROVIDER_TIMEOUT"
                error_message = row.error_message or "总结任务的处理次数已用完。"
                raise AIError(error_code, error_message, True)
            if isinstance(row, GenerationJob):
                if repair and row.repaired and not (row.checkpoint or {}).get("corrected"):
                    raise _quality_error()
                if repair:
                    row.repaired = True
                    # Mark this specific dispatch as in flight. If it times out,
                    # the durable queue must not replay a potentially paid call.
                    row.checkpoint = {**(row.checkpoint or {}), "corrected": False}
                row.phase = phase
                if operation.__name__ == "assess_quiz_request":
                    row.checkpoint = {
                        **(row.checkpoint or {}),
                        "noQuizAssessmentAttempted": True,
                    }
                policy = row.model_policy
                configured_key = (
                    (
                        self.settings.dashscope_api_key.get_secret_value()
                        if policy
                        and policy.get("stages", {}).get(stage, {}).get("provider") == "qwen"
                        else self.settings.deepseek_api_key.get_secret_value()
                    )
                    if policy
                    else ""
                )
                # In-process test doubles can exercise existing graph behavior without
                # provider credentials; production ChatAI instances always honor snapshots.
                if policy is not None and (configured_key or isinstance(self.ai, ChatAI)):
                    selected = self._stage_client(policy, stage)
            else:
                user_id = session.scalar(select(Record.user_id).where(Record.id == row.record_id))
                if user_id is None:
                    raise _LeaseLost()
                try:
                    reserve_summary_quota(session, user_id, utcnow(), self.settings)
                except QuotaReached:
                    raise AIError(
                        "RATE_LIMITED", "今天的总结用量已达上限，基础结果仍可查看。", True
                    ) from None
                if row.pending_manual_retry:
                    row.retry_count += 1
            row.call_count += 1
            call_number = row.call_count
            selected_operation = (
                getattr(selected, operation.__name__) if selected is not self.ai else operation
            )
            actual_model = getattr(selected, "model", self.settings.ai_model)
            row.model_name = actual_model
            timeout = self._stage_timeout(row, stage)
            row.lease_until = min(utcnow() + timeout, row.expires_at)
            if isinstance(row, GenerationJob) and row.model_policy is not None:
                session.add(
                    GenerationModelCall(
                        job_id=row.id,
                        call_number=call_number,
                        stage=stage,
                        provider=getattr(selected, "provider", self.settings.ai_provider),
                        model=actual_model,
                        status="pending",
                        started_at=started_at,
                    )
                )
        take_model_usage()
        succeeded = False
        try:
            result = selected_operation(*args, **(operation_kwargs or {}))
            succeeded = True
            return result
        finally:
            usage = take_model_usage()
            if (
                call_number is not None
                and isinstance(claim.kind, type)
                and claim.kind is GenerationJob
            ):
                with self.sessions.begin() as session:
                    record = session.scalar(
                        select(GenerationModelCall).where(
                            GenerationModelCall.job_id == claim.row_id,
                            GenerationModelCall.call_number == call_number,
                        )
                    )
                    current = session.get(GenerationJob, claim.row_id, with_for_update=True)
                    owns_lease = bool(
                        current
                        and current.status == "RUNNING"
                        and current.lease_token == claim.token
                        and current.lease_until
                        and current.lease_until > utcnow()
                    )
                    if record is not None:
                        suffix = "" if owns_lease else "_late"
                        record.status = ("succeeded" if succeeded else "failed") + suffix
                        record.duration_ms = round((monotonic() - started_clock) * 1000)
                        if usage:
                            record.input_tokens = usage.get("input_tokens")
                            record.cached_input_tokens = usage.get("cached_input_tokens")
                            record.output_tokens = usage.get("output_tokens")
                        if (
                            succeeded
                            and operation.__name__ == "assess_quiz_request"
                            and owns_lease
                            and isinstance(result, dict)
                            and current is not None
                        ):
                            current.checkpoint = {
                                **(current.checkpoint or {}),
                                "noQuizAssessment": result,
                            }

    @staticmethod
    def _stage_for(operation: Callable[..., dict]) -> str:
        return {
            "assess_quiz_request": "planning",
            "plan_topic": "planning",
            "assess_sources": "sources",
            "generate_grounded": "generation",
            "review_grounded": "review",
            "repair_grounded": "repair",
            "rewrite_retrieval_query": "planning",
            "classify_rag_study_scope": "planning",
            "plan_rag_document_batch": "sources",
            "assess_rag_evidence": "sources",
            "assess_video_evidence": "sources",
            "assess_webpage_evidence": "sources",
            "generate_rag_grounded": "generation",
        }.get(getattr(operation, "__name__", ""), "summary")

    def _stage_client(self, policy: dict, stage: str) -> ChatAI:
        if policy.get("version") != 1 or stage not in policy.get("stages", {}):
            raise AIError("MODEL_CONFIGURATION_INVALID", "生成策略配置无效。", False)
        entry = policy["stages"][stage]
        provider, model, timeout = entry["provider"], entry["model"], float(entry["timeout"])
        key = (provider, model, timeout)
        if key in self._stage_clients:
            return self._stage_clients[key]
        secret = (
            self.settings.dashscope_api_key
            if provider == "qwen"
            else self.settings.deepseek_api_key
        ).get_secret_value()
        if not secret:
            raise AIError("MODEL_CONFIGURATION_INVALID", "生成策略缺少模型凭据。", False)
        client = (
            QwenAI(secret, model, timeout, self.settings.dashscope_base_url)
            if provider == "qwen"
            else DeepSeekAI(secret, model, timeout)
        )
        self._stage_clients[key] = client
        return client

    def _stage_timeout(self, row: Task, stage: str) -> timedelta:
        if isinstance(row, GenerationJob) and row.model_policy is not None:
            config = row.model_policy.get("stages", {}).get(stage, {})
            return timedelta(
                seconds=float(config.get("timeout", self.settings.model_timeout))
                + max(10, 2 * self.settings.worker_poll_seconds)
            )
        return self.lease_duration

    def _generate(self, claim: _Claim) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim)
            assert isinstance(row, GenerationJob)
            checkpoint = row.checkpoint or {}
            topic_key = row.topic_key
            topic_input = row.topic_input
            topic_title = row.topic_title
            repair_started = row.repaired
            expected_rules = (
                RAG_RULES_VERSION
                if row.source == "RAG"
                else "video-v1"
                if row.source == "VIDEO"
                else WEBPAGE_RULES_VERSION
                if row.source == "WEBPAGE"
                else GRAPH_RULES_VERSION
            )
            if row.rules_version != expected_rules:
                legacy_topic = checkpoint.get("topic")
                video_source = checkpoint.get("video") if row.source == "VIDEO" else None
                webpage_source = checkpoint.get("webpage") if row.source == "WEBPAGE" else None
                if isinstance(legacy_topic, dict):
                    topic_input = (
                        topic_input
                        or legacy_topic.get("originalInput")
                        or legacy_topic.get("title")
                    )
                checkpoint = {
                    "inputSource": "saved_topic" if topic_key else "question",
                }
                if row.source == "RAG" and row.source_document_id:
                    checkpoint.update(
                        routeSource="RAG",
                        ragDocumentId=row.source_document_id,
                        ragStudyScope="FOCUSED",
                    )
                if row.source == "VIDEO" and isinstance(video_source, dict):
                    checkpoint.update(
                        inputSource="video_url", routeSource="VIDEO", video=video_source
                    )
                if row.source == "WEBPAGE" and isinstance(webpage_source, dict):
                    checkpoint.update(
                        inputSource="webpage_url",
                        routeSource="WEBPAGE",
                        webpage=webpage_source,
                    )
                row.rules_version = expected_rules
                row.repaired = False
                repair_started = False
                row.checkpoint = checkpoint
                if row.model_policy is None:
                    try:
                        row.model_policy = self.settings.quiz_model_policy()
                    except ValueError:
                        raise AIError(
                            "MODEL_CONFIGURATION_INVALID", "生成策略配置无效。", False
                        ) from None
            source, owner_id, document_id = row.source, row.user_id, row.source_document_id

        if source not in {"TOPIC", "RAG", "VIDEO", "WEBPAGE"}:
            raise AIError("GENERATION_SOURCE_INVALID", "生题来源无效，请重新提交。", False)

        assessment_input = topic_input or (topic_title if source == "TOPIC" else "") or ""
        source_available = source in {"VIDEO", "WEBPAGE"} or (
            source == "RAG" and document_id is not None
        )
        precheck = deterministic_assessment(assessment_input, source_available=source_available)
        cached_assessment = checkpoint.get("noQuizAssessment")
        if precheck is not None:
            assessment = precheck
        elif cached_assessment is not None:
            assessment = cached_assessment
        elif checkpoint.get("noQuizAssessmentAttempted"):
            raise AIError(
                "QUIZ_ASSESSMENT_UNAVAILABLE", "暂时无法判断该请求，请稍后重新提交。", True
            )
        else:
            self._set_phase(claim, "NO_QUIZ_ASSESSMENT")
            assessment = NO_QUIZ_ASSESSMENT_GRAPH.invoke(
                {
                    "topic": assessment_input,
                    "source": source,
                    "has_document": source == "RAG" and document_id is not None,
                },
                {"recursion_limit": 8},
                context=NoQuizContext(self, claim),
            )
        if not assessment.get("allowed"):
            feedback = {
                "NON_LEARNING": "当前内容不适合生成练习，请输入一个学习主题或具体问题。",
                "MALICIOUS_INSTRUCTION": "无法围绕规避安全要求、泄露信息或攻击行为生成练习。可以改为学习安全防护或风险识别。",
                "UNLAWFUL_PURPOSE": "无法围绕实施违法行为生成练习。可以改为了解相关法律、风险或预防措施。",
                "VULGAR_EXPLICIT": "无法围绕露骨或低俗内容生成练习，请改为健康、正当的学习主题。",
                "AMBIGUOUS": "我还不确定你想学习什么，请补充一个主题或具体问题。",
            }
            reason = assessment.get("reason")
            if reason not in feedback:
                raise AIError("QUIZ_ASSESSMENT_UNAVAILABLE", "无法完成请求分类，请稍后重试。", True)
            with self.sessions.begin() as session:
                row = self._owned(session, claim, lock=True)
                assert isinstance(row, GenerationJob)
                row.status = "REJECTED"
                row.error_code = reason
                row.error_message = feedback[reason]
                row.error_retryable = False
                row.topic_key = None
                row.topic_title = None
                row.topic_version = None
                row.source_document_id = None
                row.review_diagnostics = None
                _clear_lease(row)
            logger.info("Worker task ended task=%s status=REJECTED code=%s", claim.row_id, reason)
            return

        # A classifier response that arrives after lease loss must not start a source graph.
        with self.sessions.begin() as session:
            self._owned(session, claim)
        if source == "RAG":
            if not document_id:
                raise AIError("DOCUMENT_UNAVAILABLE", "所选资料已不可用，请重新选择。", False)
            self._generate_rag_graph(claim, checkpoint, owner_id, document_id, topic_input)
        elif source == "VIDEO":
            self._generate_video_graph(claim, checkpoint, topic_input)
        elif source == "WEBPAGE":
            self._generate_webpage_graph(claim, checkpoint, topic_input)
        elif source == "TOPIC":
            self._generate_graph(claim, checkpoint, topic_key, topic_input, repair_started)
        else:
            raise AIError("GENERATION_SOURCE_INVALID", "生题来源无效，请重新提交。", False)

    def _generate_rag_graph(
        self, claim: _Claim, checkpoint: dict, user_id: str, document_id: str, question: str | None
    ) -> None:
        with tracing_context(enabled=False):
            result = RAG_GENERATION_GRAPH.invoke(
                {
                    "user_id": user_id,
                    "document_id": document_id,
                    "question": question or "",
                    "checkpoint": checkpoint,
                    "retrieval_round": 0,
                    "repaired": False,
                    "issues": [],
                },
                {"recursion_limit": 24},
                context=RAGContext(self, claim),
            )
        self._publish_generation(claim, result["topic"], result["quiz"], result["evidence"])

    def _generate_webpage_graph(
        self, claim: _Claim, checkpoint: dict, question: str | None
    ) -> None:
        from app.worker.webpage_workflow import WEBPAGE_GENERATION_GRAPH, WebpageContext

        with tracing_context(enabled=False):
            result = WEBPAGE_GENERATION_GRAPH.invoke(
                {"checkpoint": checkpoint, "question": question or ""},
                {"recursion_limit": 12},
                context=WebpageContext(self, claim),
            )
        self._publish_generation(claim, result["topic"], result["quiz"], result["evidence"])

    def _generate_video_graph(self, claim: _Claim, checkpoint: dict, question: str | None) -> None:
        try:
            with tracing_context(enabled=False):
                result = VIDEO_GENERATION_GRAPH.invoke(
                    {"checkpoint": checkpoint, "question": question or ""},
                    {"recursion_limit": 12},
                    context=VideoContext(self, claim),
                )
        except AIError as error:
            if not error.retryable:
                from app.worker.video_asr import delete_staged_audio

                delete_staged_audio(self.settings, checkpoint.get("videoAudioObjectKey"))
            raise
        self._publish_generation(claim, result["topic"], result["quiz"], result["evidence"])

    def _set_phase(self, claim: _Claim, phase: str) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            row.phase = phase

    def _checkpoint(self, claim: _Claim) -> dict:
        with self.sessions() as session:
            row = self._owned(session, claim)
            assert isinstance(row, GenerationJob)
            return dict(row.checkpoint or {})

    def _extend_lease(self, claim: _Claim, seconds: float) -> None:
        """Keep a generation claim alive while optional image tasks are polled."""
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            row.lease_until = min(utcnow() + timedelta(seconds=seconds), row.expires_at)

    def _generate_graph(
        self,
        claim: _Claim,
        checkpoint: dict,
        topic_key: str | None,
        topic_input: str | None,
        repair_started: bool,
    ) -> None:
        legacy_topic = checkpoint.get("topic")
        if isinstance(legacy_topic, dict) and "retrievalPlan" not in legacy_topic:
            checkpoint = {key: checkpoint[key] for key in ("inputSource",) if key in checkpoint}
            topic_input = (
                topic_input or legacy_topic.get("originalInput") or legacy_topic.get("title")
            )
            with self.sessions.begin() as session:
                row = self._owned(session, claim, lock=True)
                assert isinstance(row, GenerationJob)
                row.checkpoint = {
                    **checkpoint,
                    **{
                        key: value
                        for key, value in (row.checkpoint or {}).items()
                        if key in {"noQuizAssessment", "noQuizAssessmentAttempted"}
                    },
                }
        with tracing_context(enabled=False):
            result = GENERATION_GRAPH.invoke(
                {
                    "source": checkpoint.get("inputSource")
                    or ("saved_topic" if topic_key else "question"),
                    "topic_key": topic_key,
                    "topic_input": topic_input,
                    "checkpoint": checkpoint,
                    "repair_started": repair_started,
                },
                {"recursion_limit": 24},
                context=GenerationContext(self, claim),
            )
        self._publish_generation(claim, result["topic"], result["quiz"], result["evidence"])

    def _publish_generation(
        self, claim: _Claim, topic: dict, quiz: dict, evidence: list[dict]
    ) -> None:
        # Route-specific image work must stay outside the publication transaction.
        with self.sessions() as session:
            row = self._owned(session, claim)
            assert isinstance(row, GenerationJob)
            source = row.source
            user_id = row.user_id
            document_id = row.source_document_id
            document = (
                session.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.id == document_id,
                        KnowledgeDocument.user_id == user_id,
                    )
                )
                if source == "RAG" and document_id is not None
                else None
            )
            document_title = document.filename if document is not None else None
        if source != "RAG":
            if self.settings.question_illustration_ready:
                self._set_phase(claim, "PREPARING_ILLUSTRATIONS")
            try:
                from app.worker.question_illustrations import enrich_quiz

                quiz = enrich_quiz(self, claim, quiz)
            except (ImportError, AIError, ValueError, TypeError) as error:
                logger.info(
                    "Question illustration enrichment skipped task=%s error=%s",
                    claim.row_id,
                    type(error).__name__,
                )
        elif document_id is not None and document_title is not None:
            try:
                from app.worker.rag_source_images import match_rag_source_images

                with self.sessions() as session:
                    images = session.scalars(
                        select(KnowledgeDocumentImage).where(
                            KnowledgeDocumentImage.document_id == document_id,
                            KnowledgeDocumentImage.user_id == user_id,
                        )
                    ).all()
                    captions = session.scalars(
                        select(KnowledgeDocumentImageCaption).where(
                            KnowledgeDocumentImageCaption.document_id == document_id,
                            KnowledgeDocumentImageCaption.user_id == user_id,
                        )
                    ).all()
                assignments = match_rag_source_images(
                    quiz,
                    evidence,
                    document_id=document_id,
                    document_title=document_title,
                    image_references={image.source_reference for image in images},
                    captions=[
                        {
                            "sourceReference": caption.source_reference,
                            "caption": caption.caption,
                        }
                        for caption in captions
                    ],
                )
                for question in quiz.get("questions", []):
                    if isinstance(question, dict):
                        question_id = question.get("questionId")
                        if question_id in assignments and not question.get("illustration"):
                            question["illustration"] = assignments[question_id]
            except Exception as error:  # noqa: BLE001
                # This optional source-image path must never block publishing a quiz.
                logger.info(
                    "RAG source image association skipped task=%s error=%s",
                    claim.row_id,
                    type(error).__name__,
                )
        self._set_phase(claim, "FINALIZING")
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            now = utcnow()
            topic["topicKey"] = generation_topic_key(row.id)
            session.add(
                Quiz(
                    job_id=row.id,
                    user_id=row.user_id,
                    topic_key=topic["topicKey"],
                    topic_title=topic["title"],
                    content=quiz,
                    evidence=evidence,
                    ai_generated=True,
                    created_at=now,
                    expires_at=now + timedelta(hours=self.settings.quiz_hours),
                    rules_version=row.rules_version,
                )
            )
            row.topic_key = topic["topicKey"]
            row.topic_version = topic["version"]
            _set_review_dispositions(row, quiz["questions"])
            if row.source in {"TOPIC", "RAG", "VIDEO", "WEBPAGE"} and "scope" in topic:
                topic.setdefault("evidenceAt", now.isoformat())
                if row.source == "VIDEO":
                    topic.setdefault("retrievalPlan", {"freshness": "stable"})
                if row.source == "WEBPAGE":
                    topic["scope"] = topic["scope"][:240]
                self._save_topic(session, row.user_id, topic, now)
            if row.source == "VIDEO":
                video = (row.checkpoint or {}).get("video", {})
                row.checkpoint = {
                    "routeSource": "VIDEO",
                    "video": {key: video[key] for key in ("platform", "url") if key in video},
                    "videoTranscriptSource": (row.checkpoint or {}).get("videoTranscriptSource"),
                }
            _succeed(row)

    def _save_topic(self, session: Session, user_id: str, topic: dict, now: datetime) -> None:
        evidence_at = datetime.fromisoformat(topic["evidenceAt"])
        statement = insert(SavedTopic).values(
            user_id=user_id,
            topic_key=topic["topicKey"],
            title=topic["title"],
            original_input=topic.get("originalInput"),
            scope=topic["scope"],
            evidence=topic["evidence"],
            retrieval_plan=topic.get("retrievalPlan"),
            evidence_at=evidence_at,
            updated_at=now,
        )
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[SavedTopic.user_id, SavedTopic.topic_key],
                set_={
                    "title": statement.excluded.title,
                    "original_input": statement.excluded.original_input,
                    "scope": statement.excluded.scope,
                    "evidence": statement.excluded.evidence,
                    "retrieval_plan": statement.excluded.retrieval_plan,
                    "evidence_at": statement.excluded.evidence_at,
                    "updated_at": statement.excluded.updated_at,
                },
                where=statement.excluded.evidence_at >= SavedTopic.evidence_at,
            )
        )

    def _set_reading_sources(self, claim: _Claim) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            row.phase = "READING_SOURCES"

    def _resolve_intent(
        self,
        claim: _Claim,
        topic_input: str,
        checkpoint: dict,
    ) -> dict:
        intent = checkpoint.get("intent")
        if intent is None:
            scope = checkpoint.get("savedScope")
            model_input = f"主题：{topic_input}\n学习范围：{scope}" if scope else topic_input
            intent = self._model_call(
                claim,
                self.ai.plan_topic,
                model_input,
                slots_needed=4,
                phase="RESOLVING_TOPIC",
            )
            intent["queries"] = search_terms(intent["queries"])
            asks_for_current = bool(CURRENT_HINT.search(model_input))
            if asks_for_current and intent["freshness"] == "stable":
                intent["freshness"] = "current"
            elif not asks_for_current and intent["freshness"] == "current":
                # The planner sometimes labels a stable definition question as
                # time-sensitive. Only the user's request should narrow sources
                # to the last seven days.
                intent["freshness"] = "stable"
            if (
                intent["needsClarification"]
                or not normalize(intent["title"])
                or not intent["queries"]
            ):
                raise AIError(
                    "TOPIC_NEEDS_CLARIFICATION", "请补充想了解的概念或缩小主题范围。", False
                )
            with self.sessions.begin() as session:
                row = self._owned(session, claim, lock=True)
                assert isinstance(row, GenerationJob)
                row.topic_title = intent["title"]
                row.checkpoint = {**(row.checkpoint or {}), "intent": intent}

        return intent

    def _update_checkpoint(self, claim: _Claim, **values) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            row.checkpoint = {**(row.checkpoint or {}), **values}

    def _append_review_diagnostics(self, claim: _Claim, findings: list[dict]) -> None:
        """Persist bounded private findings outside the resumable checkpoint."""
        bounded_findings = []
        for finding in findings[:24]:
            bounded_findings.append(
                {
                    "questionId": finding.get("questionId"),
                    "stem": str(finding.get("stem") or "")[:500] or None,
                    "optionId": finding.get("optionId"),
                    "optionText": str(finding.get("optionText") or "")[:200] or None,
                    "issueCode": str(finding.get("issueCode") or "other")[:48],
                    "reason": str(finding.get("reason") or "")[:500],
                    "evidenceIds": [str(item)[:64] for item in finding.get("evidenceIds", [])[:8]],
                    "disposition": "pending",
                }
            )
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            rounds = list(row.review_diagnostics or [])
            if len(rounds) >= 16:
                rounds = rounds[-15:]
            next_round = max((item.get("round", 0) for item in rounds), default=0) + 1
            rounds.append({"round": next_round, "findings": bounded_findings})
            row.review_diagnostics = rounds

    def _save_candidate(self, claim: _Claim, candidate: dict, *, corrected: bool) -> None:
        self._update_checkpoint(
            claim, candidate=candidate, corrected=corrected, reviewResult=None, approvedQuiz=None
        )

    def _validate_structure(
        self,
        topic: dict,
        raw: dict,
        *,
        allow_partial: bool = False,
        minimum_questions: int = 6,
        maximum_questions: int = TOTAL_QUESTIONS,
        strict_options: bool = True,
    ) -> tuple[dict | None, list[str]]:
        try:
            validated = validate_quiz(
                raw,
                topic,
                strict_options=strict_options,
                allow_partial=allow_partial,
                minimum_questions=minimum_questions,
                maximum_questions=maximum_questions,
            )
            quiz = validated.model_dump(mode="json", by_alias=True)
        except ValueError as error:
            return None, _validation_issues(error, raw)
        return quiz, []

    def _summarize(self, claim: _Claim) -> None:
        with self.sessions.begin() as session:
            summary_row = self._owned(session, claim)
            record = session.get(Record, claim.row_id)
            if record is None:
                raise _LeaseLost()
            snapshot = {
                "topicTitle": record.topic_title,
                "takeaways": record.takeaways,
                "takeawayEvidence": record.takeaway_evidence,
                "answers": record.answers,
            }
            if summary_row.error_code == "SUMMARY_QUALITY_FAILED" and summary_row.error_message:
                snapshot["validationFeedback"] = summary_row.error_message
        raw = self._model_call(claim, self.ai.summarize, snapshot)
        try:
            summary = validate_summary(raw, snapshot).model_dump(mode="json", by_alias=True)
        except ValueError as error:
            logger.warning(
                "Summary validation failed task=%s error_type=%s",
                claim.row_id,
                type(error).__name__,
            )
            reasons = {
                "Mistake notes must reflect the actual score",
                "Invalid learning record citation",
                "A mistake note must only reference actual mistakes",
                "Mistake evidence must correspond to the cited wrong answers",
            }
            reason = str(error) if str(error) in reasons else "学习总结的引用或格式不符合要求。"
            raise AIError("SUMMARY_QUALITY_FAILED", reason, True) from None
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, RecordSummary)
            row.content = summary
            _succeed(row)

    def _handle_error(self, claim: _Claim, error: AIError) -> None:
        try:
            with self.sessions.begin() as session:
                row = self._owned(session, claim, lock=True)
                needed = 1
                can_resume = True
                if isinstance(row, GenerationJob):
                    checkpoint = row.checkpoint or {}
                    needed = 1 if "candidate" in checkpoint else 2
                    if row.repaired and not checkpoint.get("corrected"):
                        # A dispatched correction is never replayed when its outcome is
                        # uncertain (for example, a timeout). A schema error means the
                        # provider did return a response, so allow one bounded retry.
                        schema_retries = int(checkpoint.get("repairSchemaRetries", 0))
                        can_retry_invalid_response = (
                            error.code == "PROVIDER_INVALID_OUTPUT" and schema_retries < 1
                        )
                        can_resume = can_retry_invalid_response
                        if can_retry_invalid_response:
                            row.checkpoint = {
                                **checkpoint,
                                "corrected": True,
                                "repairSchemaRetries": schema_retries + 1,
                            }
                retry_after = error.retry_after if isinstance(error, SearchError) else None
                delay = timedelta(
                    seconds=(
                        15
                        if error.code == "VIDEO_ASR_PENDING"
                        else max(2 ** min(max(row.call_count, 1), 5), retry_after or 0)
                    )
                )
                next_run_at = utcnow() + delay
                schedule = (
                    error.retryable
                    and can_resume
                    and error.code
                    not in {
                        "GENERATION_QUALITY_FAILED",
                        "RATE_LIMITED",
                        "QUIZ_ASSESSMENT_UNAVAILABLE",
                    }
                    and row.call_count + needed <= self._call_limit(row)
                    and next_run_at < row.expires_at
                )
                if schedule:
                    row.status = "QUEUED"
                    row.next_run_at = next_run_at
                else:
                    row.status = "FAILED"
                    if isinstance(row, GenerationJob) and error.code == "PROVIDER_INVALID_OUTPUT":
                        error = _quality_error()
                    if isinstance(row, GenerationJob):
                        _set_review_dispositions(row, [])
                row.error_code = error.code
                row.error_message = error.message
                row.error_retryable = error.retryable and (
                    isinstance(row, GenerationJob)
                    or (row.retry_count == 0 and row.call_count < self.settings.max_summary_calls)
                )
                _clear_lease(row)
        except _LeaseLost:
            return
        logger.info(
            "Worker task ended task=%s status=%s code=%s", claim.row_id, row.status, error.code
        )

    def cleanup(self) -> None:
        """Expire tasks against their deadlines and remove short-lived data."""
        now = utcnow()
        with self.sessions.begin() as session:
            self._expire_tasks(session, GenerationJob, now)
            self._expire_tasks(session, RecordSummary, now)
            session.execute(
                update(Attempt)
                .where(
                    Attempt.status == "ACTIVE",
                    Attempt.quiz_id.in_(select(Quiz.id).where(Quiz.expires_at <= now)),
                )
                .values(status="ABANDONED")
            )
            session.execute(
                delete(Quiz).where(
                    Quiz.expires_at <= now - timedelta(hours=24),
                    ~exists().where(
                        SavedTopic.user_id == Quiz.user_id, SavedTopic.topic_key == Quiz.topic_key
                    ),
                )
            )
            session.execute(
                delete(GenerationJob).where(
                    GenerationJob.status.in_(("SUCCEEDED", "FAILED", "REJECTED")),
                    GenerationJob.created_at <= now - timedelta(hours=48),
                    ~exists().where(Quiz.job_id == GenerationJob.id),
                )
            )
            session.execute(delete(SessionRow).where(SessionRow.expires_at <= now))
            session.execute(delete(RateLimit).where(RateLimit.expires_at <= now))

    def _expire_tasks(self, session: Session, kind: TaskType, now: datetime) -> None:
        rows = session.scalars(
            select(kind)
            .where(
                kind.expires_at <= now,
                or_(
                    kind.status == "QUEUED",
                    and_(
                        kind.status == "RUNNING",
                        or_(kind.lease_until.is_(None), kind.lease_until <= now),
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        deadline = _deadline_error()
        for row in rows:
            row.status = "FAILED"
            row.error_code = deadline.code
            row.error_message = deadline.message
            row.error_retryable = isinstance(row, GenerationJob) or (
                row.retry_count == 0 and row.call_count < self.settings.max_summary_calls
            )
            _clear_lease(row)
