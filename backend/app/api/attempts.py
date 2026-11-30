from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import DB, CurrentUser, IdempotencyKey, digest
from app.api.errors import ApiError, ErrorView, not_found
from app.db import (
    Attempt,
    AttemptAnswer,
    CoinSettlement,
    FavoriteItem,
    GenerationJob,
    MistakeItem,
    Quiz,
    Record,
    RecordSummary,
    SavedTopic,
    User,
    new_id,
    utcnow,
)
from app.domain.questions import question_fingerprint
from app.domain.quizzes import RULES_VERSION, Identifier, Option, QuestionType
from app.domain.summaries import RULES_VERSION as SUMMARY_RULES_VERSION
from app.domain.topics import EvidenceView
from app.quota import QuotaReached, reserve_quota
from app.services.coin_ledger import add_coin_ledger_entry
from app.services.mistakes import record_wrong_answer
from app.services.question_illustrations import public_question_illustration

router = APIRouter(
    responses={
        401: {"model": ErrorView},
        404: {"model": ErrorView},
        409: {"model": ErrorView},
        422: {"model": ErrorView},
        429: {"model": ErrorView},
    }
)


class QuizView(BaseModel):
    quizId: str
    quizExpiresAt: datetime


class QuestionIllustrationView(BaseModel):
    url: str
    mimeType: Literal[
        "image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"
    ]
    width: int | None = None
    height: int | None = None
    sourceText: str | None = None


class QuestionView(BaseModel):
    questionId: str
    type: QuestionType
    stem: str
    options: list[Option]
    index: int
    aiGenerated: bool
    illustration: QuestionIllustrationView | None = None


class StartAttempt(BaseModel):
    quizId: UUID


class DraftAnswer(BaseModel):
    selectedOptionIds: list[Identifier] = Field(max_length=8)


class AttemptView(QuizView):
    attemptId: str
    topicTitle: str
    status: Literal["ACTIVE", "PASSED", "ABANDONED"]
    purpose: Literal["LEARNING", "PRACTICE"]
    answeredCount: int
    totalQuestions: int
    answeredQuestionIndexes: list[int] = Field(default_factory=list)
    correctQuestionIndexes: list[int] = Field(default_factory=list)
    question: QuestionView | None = None
    draftOptionIds: list[str] = Field(default_factory=list)
    recordId: str | None = None


class ActiveAttempts(BaseModel):
    items: list[AttemptView]


def project_question(
    question: dict,
    index: int,
    ai_generated: bool,
    settings=None,
    db: DB | None = None,
    user_id: str | None = None,
) -> QuestionView:
    illustration = (
        public_question_illustration(db, settings, user_id, question.get("illustration"))
        if settings
        else None
    )
    return QuestionView(
        questionId=question["questionId"],
        type=question["type"],
        stem=question["stem"],
        options=question["options"],
        index=index,
        aiGenerated=ai_generated,
        illustration=QuestionIllustrationView.model_validate(illustration)
        if illustration
        else None,
    )


def expired_quiz() -> ApiError:
    return ApiError(409, "QUIZ_EXPIRED", "这组题已到期，请重新生成。")


def key_conflict() -> ApiError:
    return ApiError(409, "IDEMPOTENCY_CONFLICT", "此请求编号已用于其他内容。")


def _owned_quiz(db: DB, quiz_id: str, user_id: str) -> Quiz:
    quiz = db.scalar(select(Quiz).where(Quiz.id == quiz_id, Quiz.user_id == user_id))
    if quiz is None:
        raise not_found()
    return quiz


def _attempt_view(db: DB, attempt: Attempt, quiz: Quiz, settings, question_index: int | None = None) -> AttemptView:
    questions = quiz.content["questions"]
    status = attempt.status
    if status == "ACTIVE" and quiz.expires_at <= utcnow():
        status = "ABANDONED"
    answers = db.scalars(
        select(AttemptAnswer).where(AttemptAnswer.attempt_id == attempt.id)
    ).all()
    answered_indexes = sorted(answer.question_index for answer in answers)
    correct_indexes = sorted(
        answer.question_index for answer in answers if answer.receipt.get("isCorrect")
    )
    answered_index_set = set(answered_indexes)
    first_unanswered = next(
        (index for index in range(len(questions)) if index not in answered_index_set), None
    )
    selected_index = question_index if question_index is not None else first_unanswered
    if selected_index is not None and not 0 <= selected_index < len(questions):
        raise not_found()
    current = (
        project_question(
            questions[selected_index],
            selected_index,
            quiz.ai_generated,
            settings,
            db,
            attempt.user_id,
        )
        if status == "ACTIVE" and selected_index is not None
        else None
    )
    record_id = (
        db.scalar(select(Record.id).where(Record.attempt_id == attempt.id))
        if status == "PASSED"
        else None
    )
    return AttemptView(
        attemptId=attempt.id,
        quizId=quiz.id,
        quizExpiresAt=quiz.expires_at,
        topicTitle=quiz.topic_title,
        status=status,
        purpose=attempt.purpose,
        answeredCount=len(answered_indexes),
        totalQuestions=len(questions),
        answeredQuestionIndexes=answered_indexes,
        correctQuestionIndexes=correct_indexes,
        question=current,
        draftOptionIds=(
            list((attempt.draft_answers or {}).get(str(selected_index), []))
            or (list(attempt.draft_option_ids or []) if selected_index == first_unanswered else [])
            if status == "ACTIVE" else []
        ),
        recordId=record_id,
    )


@router.post("/attempts", status_code=201)
def start_attempt(
    body: StartAttempt,
    db: DB,
    user_id: CurrentUser,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> AttemptView:
    quiz_id = str(body.quizId)
    same_request = select(Attempt).where(
        Attempt.user_id == user_id, Attempt.idempotency_key == idempotency_key
    )
    with db.begin():
        attempt = db.scalar(same_request)
        if attempt is not None:
            if attempt.quiz_id != quiz_id:
                raise key_conflict()
            existing_quiz = _owned_quiz(db, quiz_id, user_id)
            if db.get(GenerationJob, existing_quiz.job_id).source == "PRACTICE":
                raise key_conflict()
            return _attempt_view(db, attempt, existing_quiz, request.app.state.settings)
        quiz = _owned_quiz(db, quiz_id, user_id)
        if db.get(GenerationJob, quiz.job_id).source == "PRACTICE":
            raise not_found()
        now = utcnow()
        if quiz.expires_at <= now:
            raise expired_quiz()
        settings = request.app.state.settings
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            reserve_quota(
                db,
                f"attempt:user:{user_id}",
                start,
                start + timedelta(days=1),
                settings.user_daily_attempt_limit,
            )
        except QuotaReached:
            raise ApiError(429, "RATE_LIMITED", "今天的练习次数已达上限，请明天再试。", True)
        attempt_id = db.scalar(
            insert(Attempt)
            .values(
                user_id=user_id,
                quiz_id=quiz_id,
                idempotency_key=idempotency_key,
                created_at=now,
                rules_version=quiz.rules_version,
            )
            .on_conflict_do_nothing(constraint="uq_attempt_start_key")
            .returning(Attempt.id)
        )
        attempt = db.get(Attempt, attempt_id) if attempt_id else db.scalar(same_request)
        if attempt.quiz_id != quiz_id:
            raise key_conflict()
        return _attempt_view(db, attempt, quiz, request.app.state.settings)


@router.post("/favorites/{fingerprint}/practice", status_code=201)
@router.post("/mistakes/{fingerprint}/practice", status_code=201)
def start_mistake_practice(
    fingerprint: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    db: DB,
    user_id: CurrentUser,
    idempotency_key: IdempotencyKey,
    request: Request,
) -> AttemptView:
    favorite_practice = request.url.path.startswith("/v1/favorites/")
    collection = FavoriteItem if favorite_practice else MistakeItem
    with db.begin():
        existing = db.scalar(
            select(Attempt)
            .where(Attempt.user_id == user_id, Attempt.idempotency_key == idempotency_key)
            .with_for_update()
        )
        if existing is not None:
            if existing.purpose != "PRACTICE":
                raise key_conflict()
            quiz = _owned_quiz(db, existing.quiz_id, user_id)
            job = db.get(GenerationJob, quiz.job_id)
            if job is None or job.source != "PRACTICE" or job.input_digest != fingerprint:
                raise key_conflict()
            return _attempt_view(db, existing, quiz, request.app.state.settings)

        item = db.scalar(
            select(collection)
            .where(
                collection.user_id == user_id,
                collection.fingerprint == fingerprint,
                exists(
                    select(SavedTopic.topic_key).where(
                        SavedTopic.user_id == user_id,
                        SavedTopic.topic_key == collection.topic_key,
                    )
                ),
            )
            .with_for_update()
        )
        if item is None:
            raise not_found()

        # Another identical request may have completed while this request waited
        # for the item lock. Recheck before charging the daily attempt quota.
        existing = db.scalar(
            select(Attempt)
            .where(Attempt.user_id == user_id, Attempt.idempotency_key == idempotency_key)
            .with_for_update()
        )
        if existing is not None:
            if existing.purpose != "PRACTICE":
                raise key_conflict()
            quiz = _owned_quiz(db, existing.quiz_id, user_id)
            job = db.get(GenerationJob, quiz.job_id)
            if job is None or job.source != "PRACTICE" or job.input_digest != fingerprint:
                raise key_conflict()
            return _attempt_view(db, existing, quiz, request.app.state.settings)

        now = utcnow()
        settings = request.app.state.settings
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            reserve_quota(
                db,
                f"attempt:user:{user_id}",
                start,
                start + timedelta(days=1),
                settings.user_daily_attempt_limit,
            )
        except QuotaReached:
            raise ApiError(429, "RATE_LIMITED", "今天的练习次数已达上限，请明天再试。", True)

        job_key = f"practice-{digest(fingerprint + ':' + idempotency_key)}"
        job_id = db.scalar(
            insert(GenerationJob)
            .values(
                user_id=user_id,
                source="PRACTICE",
                topic_key=item.topic_key,
                topic_title=item.topic_title,
                input_digest=fingerprint,
                idempotency_key=job_key,
                status="SUCCEEDED",
                next_run_at=now,
                created_at=now,
                expires_at=now + timedelta(minutes=settings.job_minutes),
                model_name="mistake-practice",
                rules_version=RULES_VERSION,
            )
            .on_conflict_do_nothing(constraint="uq_generation_idempotency")
            .returning(GenerationJob.id)
        )
        job = (
            db.get(GenerationJob, job_id)
            if job_id
            else db.scalar(
                select(GenerationJob)
                .where(
                    GenerationJob.user_id == user_id,
                    GenerationJob.source == "PRACTICE",
                    GenerationJob.idempotency_key == job_key,
                )
                .with_for_update()
            )
        )
        if job is None or job.input_digest != fingerprint:
            raise key_conflict()

        quiz = db.scalar(select(Quiz).where(Quiz.job_id == job.id))
        if quiz is None:
            question = dict(item.question_snapshot)
            question.setdefault("aiGenerated", False)
            quiz = Quiz(
                job_id=job.id,
                user_id=user_id,
                topic_key=item.topic_key,
                topic_title=item.topic_title,
                content={"questions": [question]},
                evidence=item.evidence
                if favorite_practice
                else item.latest_receipt.get("evidence", []),
                ai_generated=bool(question.get("aiGenerated", False)),
                created_at=now,
                expires_at=now + timedelta(hours=settings.quiz_hours),
                rules_version=RULES_VERSION,
            )
            db.add(quiz)
            db.flush()

        attempt_id = db.scalar(
            insert(Attempt)
            .values(
                user_id=user_id,
                quiz_id=quiz.id,
                idempotency_key=idempotency_key,
                status="ACTIVE",
                answered_count=0,
                correct_count=0,
                purpose="PRACTICE",
                created_at=now,
                rules_version=RULES_VERSION,
            )
            .on_conflict_do_nothing(constraint="uq_attempt_start_key")
            .returning(Attempt.id)
        )
        attempt = (
            db.get(Attempt, attempt_id)
            if attempt_id
            else db.scalar(
                select(Attempt).where(
                    Attempt.user_id == user_id,
                    Attempt.idempotency_key == idempotency_key,
                )
            )
        )
        if attempt is None or attempt.quiz_id != quiz.id:
            raise key_conflict()
        return _attempt_view(db, attempt, quiz, request.app.state.settings)


@router.get("/attempts/active", response_model=ActiveAttempts)
def active_attempts(db: DB, user_id: CurrentUser, request: Request) -> ActiveAttempts:
    rows = db.execute(
        select(Attempt, Quiz)
        .join(Quiz, Quiz.id == Attempt.quiz_id)
        .join(GenerationJob, GenerationJob.id == Quiz.job_id)
        .where(
            Attempt.user_id == user_id,
            Attempt.status == "ACTIVE",
            Attempt.purpose == "LEARNING",
            GenerationJob.source != "PRACTICE",
            Quiz.expires_at > utcnow(),
            exists().where(
                SavedTopic.user_id == user_id,
                SavedTopic.topic_key == Quiz.topic_key,
            ),
        )
        .order_by(Attempt.created_at.desc())
    ).all()
    return ActiveAttempts(
        items=[
            _attempt_view(db, attempt, quiz, request.app.state.settings) for attempt, quiz in rows
        ]
    )


@router.get("/attempts/{attempt_id}")
def read_attempt(
    attempt_id: UUID,
    db: DB,
    user_id: CurrentUser,
    request: Request,
    question_index: int | None = Query(default=None, alias="questionIndex"),
) -> AttemptView:
    attempt = db.scalar(
        select(Attempt).where(Attempt.id == str(attempt_id), Attempt.user_id == user_id)
    )
    if attempt is None:
        raise not_found()
    quiz = _owned_quiz(db, attempt.quiz_id, user_id)
    if attempt.purpose == "LEARNING" and db.get(GenerationJob, quiz.job_id).source == "PRACTICE":
        raise not_found()
    if attempt.status == "ACTIVE" and attempt.purpose == "LEARNING":
        saved_topic_exists = db.scalar(
            select(SavedTopic.topic_key).where(
                SavedTopic.user_id == user_id,
                SavedTopic.topic_key == quiz.topic_key,
            )
        )
        if saved_topic_exists is None:
            db.execute(
                update(Attempt)
                .where(Attempt.id == attempt.id, Attempt.status == "ACTIVE")
                .values(status="ABANDONED", draft_option_ids=[])
            )
            db.commit()
            db.refresh(attempt)
    return _attempt_view(db, attempt, quiz, request.app.state.settings, question_index)


@router.put("/attempts/{attempt_id}/draft")
def save_attempt_draft(
    attempt_id: UUID,
    body: DraftAnswer,
    db: DB,
    user_id: CurrentUser,
    request: Request,
    question_index: int | None = Query(default=None, alias="questionIndex"),
) -> AttemptView:
    with db.begin():
        attempt = db.scalar(
            select(Attempt)
            .where(Attempt.id == str(attempt_id), Attempt.user_id == user_id)
            .with_for_update()
        )
        if attempt is None:
            raise not_found()
        if attempt.status != "ACTIVE":
            raise ApiError(409, "ATTEMPT_CLOSED", "本次练习已结束。")
        quiz = _owned_quiz(db, attempt.quiz_id, user_id)
        if quiz.expires_at <= utcnow():
            raise expired_quiz()
        questions = quiz.content["questions"]
        answered_indexes = set(db.scalars(
            select(AttemptAnswer.question_index).where(AttemptAnswer.attempt_id == attempt.id)
        ).all())
        target_index = question_index if question_index is not None else next(
            (index for index in range(len(questions)) if index not in answered_indexes), None
        )
        if target_index is None or not 0 <= target_index < len(questions) or target_index in answered_indexes:
            raise ApiError(409, "QUESTION_ALREADY_ANSWERED", "这道题已经提交，请选择未作答的题目。")
        question = questions[target_index]
        valid_ids = {option["optionId"] for option in question["options"]}
        selected = list(dict.fromkeys(body.selectedOptionIds))
        if not set(selected) <= valid_ids or (question["type"] != "multi" and len(selected) > 1):
            raise ApiError(422, "INVALID_SELECTION", "请选择符合当前题型的选项。")
        drafts = dict(attempt.draft_answers or {})
        drafts[str(target_index)] = selected
        attempt.draft_answers = drafts
        if target_index == next((index for index in range(len(questions)) if index not in answered_indexes), None):
            attempt.draft_option_ids = selected
        return _attempt_view(db, attempt, quiz, request.app.state.settings, target_index)


@router.get("/quizzes/{quiz_id}/latest-attempt")
def latest_attempt(quiz_id: UUID, db: DB, user_id: CurrentUser, request: Request) -> AttemptView:
    quiz = _owned_quiz(db, str(quiz_id), user_id)
    attempt = db.scalar(
        select(Attempt)
        .where(Attempt.quiz_id == quiz.id, Attempt.user_id == user_id, Attempt.status == "ACTIVE")
        .order_by(Attempt.created_at.desc(), Attempt.id.desc())
        .limit(1)
    )
    if attempt is None:
        raise not_found()
    return _attempt_view(db, attempt, quiz, request.app.state.settings)


class SubmitAnswer(BaseModel):
    selectedOptionIds: list[Identifier] = Field(min_length=1, max_length=24)


class AnswerReceipt(BaseModel):
    question: QuestionView
    selectedOptionIds: list[str]
    correctOptionIds: list[str]
    isCorrect: bool
    explanation: str
    evidence: list[EvidenceView]
    answeredCount: int
    totalQuestions: int
    coinDelta: int = 0
    coinBalance: int = 0
    coinSettlementNew: bool = False
    recordId: str | None = None


def _receipt_snapshot(receipt: AnswerReceipt, question: dict) -> dict:
    """Persist the stable OSS key in a receipt, never its expiring signed URL."""
    snapshot = receipt.model_dump(mode="json")
    illustration = question.get("illustration")
    if illustration:
        snapshot["question"]["illustrationRef"] = illustration
        snapshot["question"]["illustration"] = None
    return snapshot


def _receipt_from_snapshot(raw: dict) -> AnswerReceipt:
    """Validate stored receipts while ignoring stale URL-less illustration projections."""
    question = raw.get("question") if isinstance(raw, dict) else None
    if isinstance(question, dict) and question.get("illustrationRef"):
        raw = {**raw, "question": {**question, "illustration": None}}
    return AnswerReceipt.model_validate(raw)


def _attach_receipt_illustration(
    receipt: AnswerReceipt, raw: dict, settings, db: DB | None = None, user_id: str | None = None
) -> AnswerReceipt:
    reference = (raw.get("question") or {}).get("illustrationRef")
    illustration = public_question_illustration(db, settings, user_id, reference)
    receipt.question.illustration = (
        QuestionIllustrationView.model_validate(illustration) if illustration else None
    )
    return receipt


@router.get("/attempts/{attempt_id}/answers/{question_index}")
def read_attempt_answer(
    attempt_id: UUID, question_index: int, db: DB, user_id: CurrentUser, request: Request
) -> AnswerReceipt:
    attempt = db.scalar(
        select(Attempt).where(Attempt.id == str(attempt_id), Attempt.user_id == user_id)
    )
    if attempt is None:
        raise not_found()
    answer = db.scalar(
        select(AttemptAnswer).where(
            AttemptAnswer.attempt_id == attempt.id,
            AttemptAnswer.question_index == question_index,
        )
    )
    if answer is None:
        raise not_found()
    receipt = _receipt_from_snapshot(answer.receipt)
    receipt.coinSettlementNew = False
    return _attach_receipt_illustration(
        receipt, answer.receipt, request.app.state.settings, db, user_id
    )


def _settle_coins(db: DB, user_id: str, question: dict, is_correct: bool) -> tuple[int, int, bool]:
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise not_found()
    fingerprint = question_fingerprint(question)
    previous = db.scalar(
        select(CoinSettlement).where(
            CoinSettlement.user_id == user_id,
            CoinSettlement.question_fingerprint == fingerprint,
        )
    )
    if previous is not None:
        return 0, user.coin_balance, False
    delta = 10 if is_correct else -min(5, user.coin_balance)
    user.coin_balance += delta
    settled_at = utcnow()
    settlement_id = new_id()
    db.add(
        CoinSettlement(
            id=settlement_id,
            user_id=user_id,
            question_fingerprint=fingerprint,
            is_correct=is_correct,
            coin_delta=delta,
            created_at=settled_at,
        )
    )
    add_coin_ledger_entry(
        db,
        user_id=user_id,
        source_type="ANSWER",
        source_id=settlement_id,
        entry_type="ANSWER_CORRECT" if is_correct else "ANSWER_WRONG",
        title="答对新题" if is_correct else "答错新题",
        description=question.get("stem") if isinstance(question.get("stem"), str) else None,
        coin_delta=delta,
        balance_after=user.coin_balance,
        created_at=settled_at,
    )
    return delta, user.coin_balance, True


def _save_completed_record(
    db: DB, attempt: Attempt, quiz: Quiz, receipt: AnswerReceipt, settings, question: dict
) -> None:
    now = utcnow()
    earlier_answers = db.scalars(
        select(AttemptAnswer.receipt)
        .where(AttemptAnswer.attempt_id == attempt.id)
        .order_by(AttemptAnswer.question_index)
    ).all()
    record_id = new_id()
    receipt.recordId = record_id
    takeaways = quiz.content["takeaways"]
    source_ids = {evidence_id for item in takeaways for evidence_id in item["evidenceIds"]}
    record = Record(
        id=record_id,
        attempt_id=attempt.id,
        user_id=attempt.user_id,
        topic_title=quiz.topic_title,
        completed_at=now,
        total_questions=receipt.totalQuestions,
        correct_count=attempt.correct_count,
        takeaways=takeaways,
        takeaway_evidence=[
            source for source in quiz.evidence if source["evidenceId"] in source_ids
        ],
        answers=sorted(
            [*earlier_answers, _receipt_snapshot(receipt, question)],
            key=lambda answer: answer["question"]["index"],
        ),
    )
    db.add(record)
    db.flush()
    db.add(
        RecordSummary(
            record_id=record_id,
            status="QUEUED",
            model_name=settings.ai_model,
            rules_version=SUMMARY_RULES_VERSION,
            created_at=now,
            next_run_at=now,
            expires_at=now + timedelta(minutes=settings.job_minutes),
        )
    )


@router.put("/attempts/{attempt_id}/answers/{question_id}")
def submit_answer(
    attempt_id: UUID,
    question_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")],
    body: SubmitAnswer,
    db: DB,
    user_id: CurrentUser,
    request: Request,
) -> AnswerReceipt:
    with db.begin():
        attempt = db.scalar(
            select(Attempt)
            .where(Attempt.id == str(attempt_id), Attempt.user_id == user_id)
            .with_for_update()
        )
        if attempt is None:
            raise not_found()
        previous = db.get(AttemptAnswer, (attempt.id, question_id))
        if previous is not None:
            receipt = _receipt_from_snapshot(previous.receipt)
            receipt.coinSettlementNew = False
            return _attach_receipt_illustration(
                receipt, previous.receipt, request.app.state.settings, db, user_id
            )
        if attempt.status != "ACTIVE":
            raise ApiError(409, "ATTEMPT_CLOSED", "本次练习已结束。")
        quiz = _owned_quiz(db, attempt.quiz_id, user_id)
        if quiz.expires_at <= utcnow():
            raise expired_quiz()
        questions = quiz.content["questions"]
        index = next(
            (index for index, item in enumerate(questions) if item["questionId"] == question_id),
            None,
        )
        if index is None:
            raise not_found()
        if db.scalar(
            select(AttemptAnswer.question_id).where(
                AttemptAnswer.attempt_id == attempt.id,
                AttemptAnswer.question_index == index,
            )
        ) is not None:
            raise ApiError(409, "QUESTION_ALREADY_ANSWERED", "这道题已经提交。")
        answered_indexes = set(
            db.scalars(
                select(AttemptAnswer.question_index).where(
                    AttemptAnswer.attempt_id == attempt.id
                )
            ).all()
        )
        next_index = next(
            (candidate for candidate in range(len(questions)) if candidate not in answered_indexes),
            len(questions),
        )
        if index != next_index:
            raise ApiError(409, "OUT_OF_ORDER", "请按题目顺序完成作答。")
        question = questions[index]

        chosen = set(body.selectedOptionIds)
        ordered = [option["optionId"] for option in question["options"]]
        if not chosen <= set(ordered) or (question["type"] != "multi" and len(chosen) != 1):
            raise ApiError(422, "INVALID_SELECTION", "请选择符合当前题型的选项。")
        correct = set(question["correctOptionIds"])
        evidence = {item["evidenceId"]: item for item in quiz.evidence}
        answered_count = len(db.scalars(
            select(AttemptAnswer.question_index).where(AttemptAnswer.attempt_id == attempt.id)
        ).all()) + 1
        attempt.answered_count = answered_count
        attempt.correct_count += int(chosen == correct)
        drafts = dict(attempt.draft_answers or {})
        drafts.pop(str(index), None)
        attempt.draft_answers = drafts
        attempt.draft_option_ids = []
        receipt = AnswerReceipt(
            question=project_question(
                question, index, quiz.ai_generated, request.app.state.settings, db, user_id
            ),
            selectedOptionIds=[item for item in ordered if item in chosen],
            correctOptionIds=[item for item in ordered if item in correct],
            isCorrect=chosen == correct,
            explanation=question["explanation"],
            evidence=[
                EvidenceView.model_validate(evidence[item]) for item in question["evidenceIds"]
            ],
            answeredCount=answered_count,
            totalQuestions=len(questions),
            coinDelta=0,
            coinBalance=0,
            coinSettlementNew=False,
        )
        if attempt.purpose == "PRACTICE":
            receipt.coinBalance = db.get(User, user_id).coin_balance
        else:
            receipt.coinDelta, receipt.coinBalance, receipt.coinSettlementNew = _settle_coins(
                db, user_id, question, receipt.isCorrect
            )
        if answered_count == len(questions):
            attempt.status = "PASSED"
            if attempt.purpose != "PRACTICE":
                _save_completed_record(
                    db, attempt, quiz, receipt, request.app.state.settings, question
                )
        db.add(
            AttemptAnswer(
                attempt_id=attempt.id,
                question_id=question_id,
                question_index=index,
                receipt=_receipt_snapshot(receipt, question),
            )
        )
        if not receipt.isCorrect:
            record_wrong_answer(
                db,
                user_id=user_id,
                attempt_id=attempt.id,
                question=question,
                receipt=_receipt_snapshot(receipt, question),
                topic_key=quiz.topic_key,
                topic_title=quiz.topic_title,
                question_created_at=quiz.created_at,
                answered_at=utcnow(),
            )
        return _attach_receipt_illustration(
            receipt,
            _receipt_snapshot(receipt, question),
            request.app.state.settings,
            db,
            user_id,
        )
