from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import and_, delete, select, tuple_, update

from app.api.attempts import QuizView
from app.api.dependencies import DB, CurrentUser
from app.api.errors import ApiError, ErrorView, not_found
from app.db import Attempt, FavoriteItem, GenerationJob, Quiz, SavedTopic, utcnow
from app.domain.topics import TopicView

router = APIRouter(
    responses={401: {"model": ErrorView}, 404: {"model": ErrorView}, 422: {"model": ErrorView}}
)


class TopicList(BaseModel):
    items: list[TopicView]
    nextCursor: str | None = None


@router.get("/topics", response_model_exclude_none=True)
def list_topics(
    db: DB,
    user_id: CurrentUser,
    cursor: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> TopicList:
    statement = (
        select(Quiz, SavedTopic)
        .join(GenerationJob, GenerationJob.id == Quiz.job_id)
        .join(
            SavedTopic,
            and_(SavedTopic.user_id == Quiz.user_id, SavedTopic.topic_key == Quiz.topic_key),
        )
        .where(Quiz.user_id == user_id, GenerationJob.source != "PRACTICE")
    )
    if cursor is not None:
        try:
            stamp, quiz_id = cursor.split("|")
            created_at = datetime.fromisoformat(stamp)
            UUID(quiz_id)
            if created_at.tzinfo is None:
                raise ValueError("Invalid cursor")
        except ValueError:
            raise ApiError(422, "INVALID_INPUT", "主题列表分页已失效，请重新加载。") from None
        statement = statement.where(tuple_(Quiz.created_at, Quiz.id) < (created_at, quiz_id))
    rows = db.execute(
        statement.order_by(Quiz.created_at.desc(), Quiz.id.desc()).limit(limit + 1)
    ).all()
    page_quizzes = [quiz for quiz, _topic in rows[:limit]]
    page_quiz_ids = [quiz.id for quiz in page_quizzes]
    latest_attempts: dict[str, Attempt] = {}
    if page_quiz_ids:
        attempts = db.execute(
            select(Attempt, Quiz)
            .join(Quiz, Quiz.id == Attempt.quiz_id)
            .where(
                Attempt.user_id == user_id,
                Attempt.purpose == "LEARNING",
                Quiz.id.in_(page_quiz_ids),
            )
            .order_by(Attempt.created_at.desc())
        ).all()
        for attempt, quiz in attempts:
            latest_attempts.setdefault(quiz.id, attempt)
    items = []
    for quiz, topic in rows[:limit]:
        attempt = latest_attempts.get(quiz.id)
        items.append(
            TopicView(
                topicKey=quiz.topic_key,
                quizId=quiz.id,
                title=quiz.topic_title,
                createdAt=quiz.created_at,
                originalInput=topic.original_input,
                art="topic",
                canDelete=True,
                attemptId=attempt.id if attempt else None,
                answeredCount=attempt.answered_count if attempt else None,
                totalQuestions=len(quiz.content["questions"]),
                attemptStatus=attempt.status if attempt else None,
            )
        )
    next_cursor = None
    if len(rows) > limit:
        last = page_quizzes[-1]
        next_cursor = f"{last.created_at.isoformat()}|{last.id}"
    return TopicList(items=items, nextCursor=next_cursor)


@router.delete("/topics/{topic_key}", status_code=204)
def delete_saved_topic(topic_key: str, db: DB, user_id: CurrentUser) -> Response:
    with db.begin():
        topic = db.scalar(
            select(SavedTopic)
            .where(SavedTopic.user_id == user_id, SavedTopic.topic_key == topic_key)
            .with_for_update()
        )
        if topic is None:
            raise not_found()
        # Do not let an in-progress answer screen restore a question after its topic
        # has been removed from the user's question bank. Keep completed records intact.
        db.execute(
            update(Attempt)
            .where(
                Attempt.user_id == user_id,
                Attempt.status == "ACTIVE",
                Attempt.purpose == "LEARNING",
                Attempt.quiz_id.in_(
                    select(Quiz.id).where(
                        Quiz.user_id == user_id,
                        Quiz.topic_key == topic_key,
                    )
                ),
            )
            .values(status="ABANDONED", draft_option_ids=[])
        )
        db.execute(
            delete(FavoriteItem).where(
                FavoriteItem.user_id == user_id, FavoriteItem.topic_key == topic_key
            )
        )
        db.delete(topic)
    return Response(status_code=204)


@router.post("/topics/{topic_key}/quiz")
def open_saved_quiz(
    topic_key: str,
    db: DB,
    user_id: CurrentUser,
    request: Request,
    quizId: Annotated[UUID | None, Query()] = None,
) -> QuizView:
    with db.begin():
        if db.get(SavedTopic, (user_id, topic_key)) is None:
            raise not_found()
        quiz = db.scalar(
            select(Quiz)
            .join(GenerationJob, GenerationJob.id == Quiz.job_id)
            .where(
                Quiz.user_id == user_id,
                Quiz.topic_key == topic_key,
                GenerationJob.source != "PRACTICE",
                *([Quiz.id == str(quizId)] if quizId else []),
            )
            .order_by(Quiz.created_at.desc(), Quiz.id.desc())
            .limit(1)
            .with_for_update(of=Quiz)
        )
        if quiz is None:
            raise ApiError(404, "SAVED_QUIZ_UNAVAILABLE", "这组题尚未保存，请重新生成。")
        now = utcnow()
        if quiz.expires_at <= now:
            db.execute(
                update(Attempt)
                .where(Attempt.quiz_id == quiz.id, Attempt.status == "ACTIVE")
                .values(status="ABANDONED")
            )
            quiz.expires_at = now + timedelta(hours=request.app.state.settings.quiz_hours)
        return QuizView(quizId=quiz.id, quizExpiresAt=quiz.expires_at)
