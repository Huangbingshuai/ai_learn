"""PostgreSQL task leases and durable model call budgets."""

import logging
from collections.abc import Callable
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
    Quiz,
    RateLimit,
    Record,
    RecordSummary,
    SavedTopic,
    SessionRow,
    new_id,
    utcnow,
)
from app.domain.quizzes import GRAPH_RULES_VERSION, TOTAL_QUESTIONS, validate_quiz
from app.domain.summaries import validate_summary
from app.domain.topics import (
    live_topic_key,
    normalize,
)
from app.quota import QuotaReached, reserve_summary_quota
from app.worker.ai import AIError, ChatAI, DeepSeekAI, QwenAI, take_model_usage
from app.worker.retrieval import CURRENT_HINT, search_terms
from app.worker.search import MIN_PASSAGES, SearchError, TavilySearch
from app.worker.workflow import GENERATION_GRAPH, GenerationContext, cited_evidence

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
        if row.status in {"SUCCEEDED", "FAILED"}:
            row.checkpoint = None
            row.topic_input = None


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
        except Exception as error:  # noqa: BLE001 - contain unexpected failures to this task
            logger.error(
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
            return self.settings.max_generation_calls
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
                if repair and row.repaired:
                    raise _quality_error()
                row.repaired = row.repaired or repair
                row.phase = phase
                policy = row.model_policy
                configured_key = (
                    self.settings.dashscope_api_key.get_secret_value()
                    if policy and policy.get("stages", {}).get(stage, {}).get("provider") == "qwen"
                    else self.settings.deepseek_api_key.get_secret_value()
                ) if policy else ""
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
            selected_operation = getattr(selected, operation.__name__) if selected is not self.ai else operation
            actual_model = getattr(selected, "model", self.settings.ai_model)
            row.model_name = actual_model
            timeout = self._stage_timeout(row, stage)
            row.lease_until = min(utcnow() + timeout, row.expires_at)
            if isinstance(row, GenerationJob) and row.model_policy is not None:
                session.add(GenerationModelCall(
                    job_id=row.id,
                    call_number=call_number,
                    stage=stage,
                    provider=getattr(selected, "provider", self.settings.ai_provider),
                    model=actual_model,
                    status="pending",
                    started_at=started_at,
                ))
        take_model_usage()
        succeeded = False
        try:
            result = selected_operation(*args)
            succeeded = True
            return result
        finally:
            usage = take_model_usage()
            if call_number is not None and isinstance(claim.kind, type) and claim.kind is GenerationJob:
                with self.sessions.begin() as session:
                    record = session.scalar(select(GenerationModelCall).where(
                        GenerationModelCall.job_id == claim.row_id,
                        GenerationModelCall.call_number == call_number,
                    ))
                    if record is not None:
                        current = session.get(GenerationJob, claim.row_id)
                        owns_lease = bool(
                            current and current.status == "RUNNING"
                            and current.lease_token == claim.token
                            and current.lease_until and current.lease_until > utcnow()
                        )
                        suffix = "" if owns_lease else "_late"
                        record.status = ("succeeded" if succeeded else "failed") + suffix
                        record.duration_ms = round((monotonic() - started_clock) * 1000)
                        if usage:
                            record.input_tokens = usage.get("input_tokens")
                            record.cached_input_tokens = usage.get("cached_input_tokens")
                            record.output_tokens = usage.get("output_tokens")

    @staticmethod
    def _stage_for(operation: Callable[..., dict]) -> str:
        return {
            "plan_topic": "planning", "resolve_topic": "planning",
            "assess_sources": "sources", "select_sources": "sources",
            "generate": "generation", "generate_grounded": "generation",
            "review": "review", "review_grounded": "review",
            "repair": "repair", "repair_grounded": "repair",
        }.get(getattr(operation, "__name__", ""), "summary")

    def _stage_client(self, policy: dict, stage: str) -> ChatAI:
        if policy.get("version") != 1 or stage not in policy.get("stages", {}):
            raise AIError("MODEL_CONFIGURATION_INVALID", "生成策略配置无效。", False)
        entry = policy["stages"][stage]
        provider, model, timeout = entry["provider"], entry["model"], float(entry["timeout"])
        key = (provider, model, timeout)
        if key in self._stage_clients:
            return self._stage_clients[key]
        secret = (self.settings.dashscope_api_key if provider == "qwen"
                  else self.settings.deepseek_api_key).get_secret_value()
        if not secret:
            raise AIError("MODEL_CONFIGURATION_INVALID", "生成策略缺少模型凭据。", False)
        client = (QwenAI(secret, model, timeout, self.settings.dashscope_base_url)
                  if provider == "qwen" else DeepSeekAI(secret, model, timeout))
        self._stage_clients[key] = client
        return client

    def _stage_timeout(self, row: Task, stage: str) -> timedelta:
        if isinstance(row, GenerationJob) and row.model_policy is not None:
            config = row.model_policy.get("stages", {}).get(stage, {})
            return timedelta(seconds=float(config.get("timeout", self.settings.model_timeout))
                             + max(10, 2 * self.settings.worker_poll_seconds))
        return self.lease_duration

    def _generate(self, claim: _Claim) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim)
            assert isinstance(row, GenerationJob)
            topic_key = row.topic_key
            checkpoint = row.checkpoint or {}
            topic_input = row.topic_input
            repair_started = row.repaired
            rules_version = row.rules_version
        if rules_version == GRAPH_RULES_VERSION:
            self._generate_graph(
                claim,
                checkpoint,
                topic_key,
                topic_input,
                repair_started,
            )
            return
        if "topic" in checkpoint:
            topic = checkpoint["topic"]
        elif topic_input:
            topic = self._live_topic(claim, topic_input, checkpoint, topic_key)
        else:
            raise AIError("SOURCE_INSUFFICIENT", "当前主题的资料无法支持出题。", False)

        if "candidate" not in checkpoint:
            raw = self._model_call(claim, self.ai.generate, topic, slots_needed=2)
            self._save_candidate(claim, raw, corrected=False)
        else:
            if repair_started and not checkpoint["corrected"]:
                raise _deadline_error()
            raw = checkpoint["candidate"]

        quiz, issues = self._validate_candidate(claim, topic, raw)
        if issues and not repair_started:
            repaired = self._model_call(
                claim,
                self.ai.repair,
                topic,
                quiz if quiz is not None else raw,
                issues,
                slots_needed=2,
                repair=True,
            )
            self._save_candidate(claim, repaired, corrected=True)
            quiz, issues = self._validate_candidate(claim, topic, repaired)
        if issues or quiz is None:
            raise _quality_error()

        self._publish_generation(claim, topic, quiz, cited_evidence(topic, quiz))

    def _generate_graph(
        self, claim: _Claim, checkpoint: dict, topic_key: str | None, topic_input: str | None,
        repair_started: bool, *, grounded: bool = True,
    ) -> None:
        with tracing_context(enabled=False):
            result = GENERATION_GRAPH.invoke(
                {
                    "source": checkpoint.get("inputSource") or (
                        "saved_topic" if topic_key else "question"
                    ),
                    "topic_key": topic_key,
                    "topic_input": topic_input,
                    "checkpoint": checkpoint,
                    "repair_started": repair_started,
                },
                {"recursion_limit": 24},
                context=GenerationContext(self, claim, grounded),
            )
        self._publish_generation(claim, result["topic"], result["quiz"], result["evidence"])

    def _publish_generation(
        self, claim: _Claim, topic: dict, quiz: dict, evidence: list[dict]
    ) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            now = utcnow()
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
            if "scope" in topic:
                self._save_topic(session, row.user_id, topic, now)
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

    def _live_topic(
        self, claim: _Claim, topic_input: str, checkpoint: dict, saved_key: str | None
    ) -> dict:
        intent = self._resolve_intent(claim, topic_input, checkpoint, saved_key)
        passages, evidence_at = self._search_topic(claim, intent, checkpoint)
        return self._select_topic(claim, intent, passages, evidence_at, topic_input, saved_key)

    def _resolve_intent(
        self, claim: _Claim, topic_input: str, checkpoint: dict, saved_key: str | None,
        *, grounded: bool = False,
    ) -> dict:
        intent = checkpoint.get("intent")
        if intent is None:
            scope = checkpoint.get("savedScope")
            model_input = f"主题：{topic_input}\n学习范围：{scope}" if scope else topic_input
            intent = self._model_call(
                claim,
                self.ai.plan_topic if grounded else self.ai.resolve_topic,
                model_input,
                slots_needed=4,
                phase="RESOLVING_TOPIC",
            )
            if grounded:
                intent["queries"] = search_terms(intent["queries"])
                if CURRENT_HINT.search(model_input) and intent["freshness"] == "stable":
                    intent["freshness"] = "current"
            if (
                intent["needsClarification"] or not normalize(intent["title"])
                or not intent["queries"]
            ):
                raise AIError(
                    "TOPIC_NEEDS_CLARIFICATION", "请补充想了解的概念或缩小主题范围。", False
                )
            with self.sessions.begin() as session:
                row = self._owned(session, claim, lock=True)
                assert isinstance(row, GenerationJob)
                if saved_key and row.topic_title and scope:
                    intent = {**intent, "title": row.topic_title, "scope": scope}
                row.topic_title = intent["title"]
                row.checkpoint = {**(row.checkpoint or {}), "intent": intent}

        return intent

    def _search_topic(
        self, claim: _Claim, intent: dict, checkpoint: dict
    ) -> tuple[list[dict], str]:
        passages = checkpoint.get("passages")
        evidence_at = checkpoint.get("evidenceAt")
        if passages is None:
            passages = self._find_passages(claim, list(dict.fromkeys(intent["queries"])))
            evidence_at = utcnow().isoformat()
            self._update_checkpoint(claim, passages=passages, evidenceAt=evidence_at)

        return passages, evidence_at

    def _select_topic(
        self, claim: _Claim, intent: dict, passages: list[dict], evidence_at: str,
        topic_input: str | None, saved_key: str | None,
    ) -> dict:
        insufficient = AIError(
            "SOURCE_INSUFFICIENT",
            f"找到的可信资料不足以生成 {TOTAL_QUESTIONS} 道题。请缩小范围或换个主题。",
            False,
        )
        if len(passages) < MIN_PASSAGES:
            raise insufficient
        selection = self._model_call(
            claim,
            self.ai.select_sources,
            intent,
            passages,
            slots_needed=3,
            phase="READING_SOURCES",
        )
        ids = selection["evidenceIds"]
        selected = set(ids)
        if len(selected) != len(ids) or not selected <= {item["evidenceId"] for item in passages}:
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料核对未完成，请稍后重试。", True)
        evidence = [item for item in passages if item["evidenceId"] in selected]
        if len(evidence) < MIN_PASSAGES or len({item["sourceUrl"] for item in evidence}) < 2:
            raise insufficient
        topic = {
            "topicKey": saved_key
            or live_topic_key(intent["title"]),
            "title": intent["title"],
            "originalInput": topic_input,
            "scope": intent["scope"],
            "version": "web-v1",
            "evidence": evidence,
            "evidenceAt": evidence_at,
        }
        self._update_checkpoint(claim, topic=topic)
        return topic

    def _find_passages(self, claim: _Claim, queries: list[str]) -> list[dict]:
        if hasattr(self.search, "search_batch"):
            from app.worker.job_search import _read_batch, _store_batch

            batch = _read_batch(self, claim, "initial", queries, [])
            started = monotonic()
            try:
                result = self.search.search_batch(
                    batch["queries"],
                    depth="advanced",
                    max_age_hours=24,
                    batch=batch,
                    persist=lambda current: _store_batch(
                        self, claim, "initial", current, "READING_SOURCES"
                    ),
                    phase="quiz-v2:initial",
                    task_id=claim.row_id,
                    batch_name="initial",
                )
                # The batch checkpoint already contains partial successes. Requeue while
                # a failed query is retryable so the next run resumes only that query.
                if result.error and result.error.retryable:
                    raise result.error
                return result.passages
            finally:
                logger.info(
                    "Search task=%s duration_ms=%d", claim.row_id, (monotonic() - started) * 1000
                )
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            if row.search_count >= 2:
                raise AIError("SEARCH_UNAVAILABLE", "资料检索暂时无法完成。", False)
            row.search_count += 1
            row.phase = "READING_SOURCES"
            row.lease_until = min(utcnow() + self.lease_duration, row.expires_at)
        started = monotonic()
        try:
            return self.search.passages(queries)
        finally:
            logger.info(
                "Search task=%s duration_ms=%d", claim.row_id, (monotonic() - started) * 1000
            )

    def _update_checkpoint(self, claim: _Claim, **values) -> None:
        with self.sessions.begin() as session:
            row = self._owned(session, claim, lock=True)
            assert isinstance(row, GenerationJob)
            row.checkpoint = {**(row.checkpoint or {}), **values}

    def _save_candidate(self, claim: _Claim, candidate: dict, *, corrected: bool) -> None:
        self._update_checkpoint(claim, candidate=candidate, corrected=corrected, reviewResult=None, approvedQuiz=None)

    def _validate_candidate(
        self, claim: _Claim, topic: dict, raw: dict
    ) -> tuple[dict | None, list[str]]:
        quiz, issues = self._validate_structure(topic, raw)
        if quiz is None:
            return quiz, issues
        return quiz, self._review_candidate(claim, topic, quiz)

    def _validate_structure(
        self, topic: dict, raw: dict, *, grounded: bool = False,
    ) -> tuple[dict | None, list[str]]:
        try:
            validated = validate_quiz(raw, topic, strict_options=grounded)
            if len(validated.questions) != TOTAL_QUESTIONS:
                raise ValueError(f"A new quiz must contain {TOTAL_QUESTIONS} questions")
            quiz = validated.model_dump(mode="json", by_alias=True)
        except ValueError as error:
            return None, _validation_issues(error, raw)
        return quiz, []

    def _review_candidate(self, claim: _Claim, topic: dict, quiz: dict) -> list[str]:
        verdict = self._model_call(claim, self.ai.review, topic, quiz, phase="VERIFYING")
        if not verdict["accepted"]:
            return verdict["issues"] or ["事实核验未通过"]
        return []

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
            logger.warning("Summary validation failed task=%s error_type=%s", claim.row_id, type(error).__name__)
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
                        # A dispatched correction is never sent to the provider a second time.
                        can_resume = False
                    if (
                        row.rules_version != GRAPH_RULES_VERSION
                        and error.code == "SEARCH_UNAVAILABLE" and row.search_count >= 2
                    ):
                        can_resume = False
                retry_after = error.retry_after if isinstance(error, SearchError) else None
                delay = timedelta(
                    seconds=max(2 ** min(max(row.call_count, 1), 5), retry_after or 0)
                )
                next_run_at = utcnow() + delay
                schedule = (
                    error.retryable
                    and can_resume
                    and error.code not in {"GENERATION_QUALITY_FAILED", "RATE_LIMITED"}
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
                    GenerationJob.status.in_(("SUCCEEDED", "FAILED")),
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
