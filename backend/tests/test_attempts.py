import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

DATA = Path(__file__).resolve().parent / "fixtures" / "topics"


@pytest.fixture
def fixed_data():
    return json.loads((DATA / "fixed-seasons.json").read_text())


@pytest.fixture
def play(client, login, database, settings):
    from app.db import GenerationJob, Quiz, new_id, utcnow
    from app.domain.quizzes import RULES_VERSION, validate_quiz
    from tests.topic_fixtures import get_topic_version, load_fixed_quiz

    headers = login()

    def with_key(key):
        return {**headers, "Idempotency-Key": key}

    now = utcnow()
    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    topic = get_topic_version("seasons", "v1")
    with database.begin() as db:
        job_id = new_id()
        db.add(
            GenerationJob(
                id=job_id,
                user_id=user_id,
                source="TOPIC",
                topic_key="seasons",
                topic_version="v1",
                input_digest="a" * 64,
                idempotency_key="fixture-job",
                status="SUCCEEDED",
                next_run_at=now,
                created_at=now,
                expires_at=now + timedelta(hours=1),
                model_name="test-fixture",
                rules_version=RULES_VERSION,
            )
        )
        db.add(
            Quiz(
                id=new_id(),
                job_id=job_id,
                user_id=user_id,
                topic_key="seasons",
                topic_title="测试题组",
                content=validate_quiz(load_fixed_quiz(), topic).model_dump(mode="json"),
                evidence=topic["evidence"],
                ai_generated=False,
                created_at=now,
                expires_at=now + timedelta(hours=settings.quiz_hours),
                rules_version=RULES_VERSION,
            )
        )
        quiz_id = db.scalar(select(Quiz.id).where(Quiz.job_id == job_id))
    attempt = client.post("/v1/attempts", json={"quizId": quiz_id}, headers=with_key("start"))
    assert attempt.status_code == 201, attempt.text
    return headers, quiz_id, attempt.json()


def test_attempt_projects_one_question_and_is_idempotent(client, play, login):
    headers, quiz_id, attempt = play
    assert attempt["answeredCount"] == 0
    assert attempt["totalQuestions"] == 12
    assert attempt["status"] == "ACTIVE"
    assert set(attempt["question"]) == {
        "questionId",
        "type",
        "stem",
        "options",
        "index",
        "aiGenerated",
        "illustration",
    }
    assert attempt["question"]["index"] == 0
    assert attempt["question"]["aiGenerated"] is False
    start = client.post(
        "/v1/attempts", json={"quizId": quiz_id}, headers={**headers, "Idempotency-Key": "start"}
    )
    assert start.json()["attemptId"] == attempt["attemptId"]
    other = login("device-999999")
    assert client.get(f"/v1/attempts/{attempt['attemptId']}", headers=other).status_code == 404
    assert (
        client.post(
            "/v1/attempts", json={"quizId": quiz_id}, headers={**other, "Idempotency-Key": "x"}
        ).status_code
        == 404
    )


def test_attempt_start_has_a_daily_user_limit(client, play):
    headers, quiz_id, _ = play
    client.app.state.settings.user_daily_attempt_limit = 1
    response = client.post(
        "/v1/attempts", json={"quizId": quiz_id}, headers={**headers, "Idempotency-Key": "second"}
    )
    assert (response.status_code, response.json()["code"]) == (429, "RATE_LIMITED")
    replay = client.post(
        "/v1/attempts", json={"quizId": quiz_id}, headers={**headers, "Idempotency-Key": "start"}
    )
    assert replay.status_code == 201


def test_expired_quiz_cannot_be_reopened(client, play, database):
    from app.db import Quiz, utcnow

    headers, quiz_id, attempt = play
    with database.begin() as db:
        db.get(Quiz, quiz_id).expires_at = utcnow() - timedelta(seconds=1)
    response = client.post(
        "/v1/attempts", json={"quizId": quiz_id}, headers={**headers, "Idempotency-Key": "restart"}
    )
    assert (response.status_code, response.json()["code"]) == (409, "QUIZ_EXPIRED")
    current = client.get(f"/v1/attempts/{attempt['attemptId']}", headers=headers).json()
    assert current["status"] == "ABANDONED"
    assert current["question"] is None


def choose(client, headers, attempt_id, question_id, ids):
    return client.put(
        f"/v1/attempts/{attempt_id}/answers/{question_id}",
        json={"selectedOptionIds": ids},
        headers=headers,
    )


def save_play_topic(client, headers, database):
    from app.db import SavedTopic, utcnow

    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    now = utcnow()
    with database.begin() as db:
        if db.get(SavedTopic, (user_id, "seasons")) is None:
            db.add(
                SavedTopic(
                    user_id=user_id,
                    topic_key="seasons",
                    title="测试题组",
                    original_input="测试题组",
                    scope="仅供测试",
                    evidence=[],
                    evidence_at=now,
                    updated_at=now,
                )
            )


def test_unsubmitted_selection_is_saved_to_account_and_restored(client, play, database):
    headers, _, attempt = play
    save_play_topic(client, headers, database)
    question = attempt["question"]
    selected = [question["options"][0]["optionId"]]
    saved = client.put(
        f"/v1/attempts/{attempt['attemptId']}/draft",
        json={"selectedOptionIds": selected},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    restored = client.get(f"/v1/attempts/{attempt['attemptId']}", headers=headers).json()
    assert restored["draftOptionIds"] == selected

    answer = choose(client, headers, attempt["attemptId"], question["questionId"], selected)
    assert answer.status_code == 200
    next_question = client.get(f"/v1/attempts/{attempt['attemptId']}", headers=headers).json()
    assert next_question["draftOptionIds"] == []


def test_active_attempts_and_previous_answers_are_account_scoped(
    client, play, login, fixed_data, database
):
    from app.db import SavedTopic, utcnow

    headers, _, attempt = play
    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    now = utcnow()
    with database.begin() as db:
        db.add(
            SavedTopic(
                user_id=user_id,
                topic_key="seasons",
                title="测试题组",
                original_input="测试题组",
                scope="仅供测试",
                evidence=[],
                evidence_at=now,
                updated_at=now,
            )
        )
    question = fixed_data["questions"][0]
    submitted = choose(
        client, headers, attempt["attemptId"], question["questionId"], question["correctOptionIds"]
    )
    assert submitted.status_code == 200
    active = client.get("/v1/attempts/active", headers=headers)
    assert active.status_code == 200
    assert active.json()["items"][0]["attemptId"] == attempt["attemptId"]
    previous = client.get(f"/v1/attempts/{attempt['attemptId']}/answers/0", headers=headers)
    assert previous.status_code == 200
    assert previous.json()["question"]["questionId"] == question["questionId"]
    assert (
        client.get(f"/v1/attempts/{attempt['attemptId']}/answers/1", headers=headers).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/attempts/{attempt['attemptId']}/answers/0", headers=login("another-user")
        ).status_code
        == 404
    )


def test_active_attempts_hide_legacy_quizzes_without_a_saved_user_topic(client, play):
    headers, _, _ = play

    active = client.get("/v1/attempts/active", headers=headers)

    assert active.status_code == 200
    assert active.json() == {"items": []}


def finish(client, headers, attempt_id, fixed_data, *, wrong=False, skip_last=False):
    results = []
    items = fixed_data["questions"][:-1] if skip_last else fixed_data["questions"]
    for index, item in enumerate(items):
        correct = item["correctOptionIds"]
        ids = (
            [next(opt["optionId"] for opt in item["options"] if opt["optionId"] not in correct)]
            if wrong and index == 0
            else correct
        )
        result = choose(client, headers, attempt_id, item["questionId"], ids)
        assert result.status_code == 200, result.text
        results.append(result.json())
    return results


def test_first_submission_is_locked_and_returns_sources(client, play, fixed_data, database):
    headers, _, attempt = play
    save_play_topic(client, headers, database)
    question = fixed_data["questions"][0]
    aid = attempt["attemptId"]
    qid = question["questionId"]
    assert (
        choose(client, headers, aid, fixed_data["questions"][1]["questionId"], ["o1"]).json()[
            "code"
        ]
        == "OUT_OF_ORDER"
    )
    assert choose(client, headers, aid, qid, ["unknown"]).status_code == 422
    assert choose(client, headers, aid, qid, ["o1", "o2"]).status_code == 422
    assert choose(client, headers, aid, qid, []).status_code == 422
    first = choose(client, headers, aid, qid, question["correctOptionIds"]).json()
    assert first["isCorrect"]
    assert first["evidence"][0]["sourceUrl"].startswith("https://")
    assert first["explanation"]
    response = choose(client, headers, aid, qid, ["o2"]).json()
    assert response["coinSettlementNew"] is False
    assert first["coinDelta"] == 10
    assert first["coinSettlementNew"] is True
    assert first["coinBalance"] == 10
    reviewed = client.get(f"/v1/attempts/{aid}/answers/0", headers=headers).json()
    assert reviewed["coinSettlementNew"] is False
    next_question = client.get(f"/v1/attempts/{aid}", headers=headers).json()["question"]
    assert next_question["index"] == 1


def test_coins_are_settled_once_per_user_and_question_across_attempts(
    client, play, fixed_data, database
):
    from app.db import Quiz

    headers, quiz_id, attempt = play
    first = fixed_data["questions"][0]
    good = choose(
        client, headers, attempt["attemptId"], first["questionId"], first["correctOptionIds"]
    )
    assert (good.json()["coinDelta"], good.json()["coinBalance"]) == (10, 10)

    with database.begin() as db:
        quiz = db.get(Quiz, quiz_id)
        content = quiz.content.copy()
        content["questions"] = [
            dict(first, questionId="renamed-semantic-question"),
            *content["questions"][1:],
        ]
        quiz.content = content

    restarted = client.post(
        "/v1/attempts",
        json={"quizId": quiz_id},
        headers={**headers, "Idempotency-Key": "second-attempt"},
    ).json()
    wrong = next(
        option["optionId"]
        for option in first["options"]
        if option["optionId"] not in first["correctOptionIds"]
    )
    duplicate = choose(
        client, headers, restarted["attemptId"], restarted["question"]["questionId"], [wrong]
    ).json()
    assert (duplicate["coinDelta"], duplicate["coinBalance"]) == (0, 10)
    assert duplicate["coinSettlementNew"] is False

    assert client.get("/v1/me", headers=headers).json()["coinBalance"] == 10


def test_wrong_answer_at_zero_does_not_create_negative_balance(client, play, fixed_data):
    headers, _, attempt = play
    question = fixed_data["questions"][0]
    wrong = next(
        option["optionId"]
        for option in question["options"]
        if option["optionId"] not in question["correctOptionIds"]
    )
    receipt = choose(client, headers, attempt["attemptId"], question["questionId"], [wrong]).json()
    assert (receipt["coinDelta"], receipt["coinBalance"]) == (0, 0)
    assert receipt["coinSettlementNew"] is True


def test_wrong_answer_deducts_five_without_exceeding_balance(client, play, fixed_data, database):
    from app.db import User

    headers, _, attempt = play
    current_question = attempt["question"]
    question = next(
        item
        for item in fixed_data["questions"]
        if item["questionId"] == current_question["questionId"]
    )
    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 10
    wrong = next(
        option["optionId"]
        for option in question["options"]
        if option["optionId"] not in question["correctOptionIds"]
    )
    penalty = choose(
        client, headers, attempt["attemptId"], current_question["questionId"], [wrong]
    ).json()
    assert (penalty["coinDelta"], penalty["coinBalance"]) == (-5, 5)
    assert penalty["coinSettlementNew"] is True


@pytest.mark.parametrize("complete_set", [True, False])
def test_multiple_choice_uses_exact_normalized_set(client, play, fixed_data, complete_set):
    headers, _, attempt = play
    aid = attempt["attemptId"]
    for item in fixed_data["questions"]:
        correct = item["correctOptionIds"]
        if item["type"] == "multi":
            selected = [*reversed(correct), correct[0]] if complete_set else correct[:1]
            result = choose(client, headers, aid, item["questionId"], selected).json()
            assert result["isCorrect"] is complete_set
            assert set(result["correctOptionIds"]) == set(correct)
            break
        assert choose(client, headers, aid, item["questionId"], correct).json()["isCorrect"]


def test_concurrent_choices_share_the_first_receipt(client, play):
    headers, _, attempt = play
    aid, qid = attempt["attemptId"], attempt["question"]["questionId"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda option: choose(client, headers, aid, qid, [option]).json(), ["o1", "o2"]
            )
        )
    assert {result.pop("coinSettlementNew") for result in results} == {False, True}
    assert results[0] == results[1]


def test_concurrent_answer_and_shop_redemption_share_balance_lock(
    client, play, fixed_data, database
):
    from app.db import User

    headers, _, attempt = play
    user_id = client.get("/v1/me", headers=headers).json()["userId"]
    with database.begin() as db:
        db.get(User, user_id).coin_balance = 75
    question = fixed_data["questions"][0]

    def answer():
        return choose(
            client,
            headers,
            attempt["attemptId"],
            question["questionId"],
            question["correctOptionIds"],
        )

    def redeem():
        return client.post(
            "/v1/shop/redemptions",
            headers={**headers, "Idempotency-Key": "race"},
            json={"itemId": "lin", "expectedPrice": 80},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        answer_future = pool.submit(answer)
        redemption_future = pool.submit(redeem)
        answer_result, redemption = answer_future.result(), redemption_future.result()
    assert answer_result.status_code == 200
    assert answer_result.json()["coinDelta"] == 10
    assert redemption.status_code in (200, 409)
    expected = 5 if redemption.status_code == 200 else 85
    assert client.get("/v1/me", headers=headers).json()["coinBalance"] == expected


def test_completion_is_atomic_and_scores_only_real_answers(client, play, fixed_data, database):
    from app.db import Record, RecordSummary

    headers, _, attempt = play
    aid = attempt["attemptId"]
    finish(client, headers, aid, fixed_data, wrong=True, skip_last=True)
    with database() as db:
        assert db.scalar(select(func.count()).select_from(Record)) == 0
    last = fixed_data["questions"][-1]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: choose(
                    client, headers, aid, last["questionId"], last["correctOptionIds"]
                ).json(),
                range(2),
            )
        )
    assert {result.pop("coinSettlementNew") for result in results} == {False, True}
    assert results[0] == results[1]
    rid = results[0]["recordId"]
    detail = client.get(f"/v1/records/{rid}", headers=headers).json()
    assert detail["totalQuestions"] == 12
    assert detail["correctCount"] == 11
    assert len(detail["answers"]) == 12
    assert detail["answers"][-1]["recordId"] == rid
    assert detail["aiSummary"]["status"] == "QUEUED"
    with database() as db:
        assert db.scalar(select(func.count()).select_from(Record)) == 1
        assert db.scalar(select(func.count()).select_from(RecordSummary)) == 1


def test_last_answer_rolls_back_if_record_write_fails(client, play, fixed_data, database, settings):
    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from app.db import Attempt, AttemptAnswer, Record, RecordSummary
    from app.main import create_app

    headers, _, attempt = play
    aid = attempt["attemptId"]
    finish(client, headers, aid, fixed_data, skip_last=True)
    with database.begin() as db:
        db.execute(
            text("ALTER TABLE records ADD CONSTRAINT test_reject_record CHECK (correct_count < 0)")
        )
    last = fixed_data["questions"][-1]
    with TestClient(create_app(settings, database), raise_server_exceptions=False) as failing:
        result = choose(failing, headers, aid, last["questionId"], last["correctOptionIds"])
    assert result.status_code == 500
    with database.begin() as db:
        assert db.get(Attempt, aid).answered_count == 11
        assert db.get(AttemptAnswer, (aid, last["questionId"])) is None
        assert db.scalar(select(func.count()).select_from(Record)) == 0
        assert db.scalar(select(func.count()).select_from(RecordSummary)) == 0
        db.execute(text("ALTER TABLE records DROP CONSTRAINT test_reject_record"))
    assert choose(client, headers, aid, last["questionId"], last["correctOptionIds"]).json()[
        "recordId"
    ]


def test_history_snapshot_survives_quiz_removal_and_is_private(
    client, play, fixed_data, login, database
):
    from app.db import Quiz

    headers, quiz_id, attempt = play
    rid = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    with database.begin() as db:
        db.delete(db.get(Quiz, quiz_id))
    response = client.get(f"/v1/records/{rid}", headers=headers)
    assert response.status_code == 200
    assert response.json()["correctCount"] == 12
    assert response.json()["answers"][0]["evidence"][0]["text"]
    other = login("device-888888")
    assert client.get("/v1/records", headers=other).json()["items"] == []
    assert client.get(f"/v1/records/{rid}", headers=other).status_code == 404


def test_history_and_attempt_reads_restore_illustration_from_stable_reference(
    client, play, fixed_data, database, monkeypatch
):
    from app.db import AttemptAnswer, Record

    headers, _, attempt = play
    aid = attempt["attemptId"]
    rid = finish(client, headers, aid, fixed_data)[-1]["recordId"]
    question_id = fixed_data["questions"][0]["questionId"]
    reference = {
        "objectKey": "question-illustrations/test/q01.png",
        "mimeType": "image/png",
        "width": 1024,
        "height": 1024,
    }
    incomplete_projection = {
        "mimeType": "image/png",
        "width": 1024,
        "height": 1024,
        "sourceText": None,
    }
    with database.begin() as db:
        answer = db.get(AttemptAnswer, (aid, question_id))
        receipt = deepcopy(answer.receipt)
        receipt["question"]["illustrationRef"] = reference
        receipt["question"]["illustration"] = incomplete_projection
        answer.receipt = receipt

        record = db.get(Record, rid)
        snapshots = deepcopy(record.answers)
        snapshots[0]["question"]["illustrationRef"] = reference
        snapshots[0]["question"]["illustration"] = incomplete_projection
        record.answers = snapshots

    monkeypatch.setattr(
        "app.api.attempts.public_question_illustration",
        lambda *_args: {
            "url": "https://private.example/refreshed.png",
            "mimeType": "image/png",
            "width": 1024,
            "height": 1024,
            "sourceText": None,
        },
    )

    history = client.get(f"/v1/records/{rid}", headers=headers)
    attempt_answer = client.get(f"/v1/attempts/{aid}/answers/0", headers=headers)
    assert history.status_code == 200
    assert history.json()["answers"][0]["question"]["illustration"]["url"] == (
        "https://private.example/refreshed.png"
    )
    assert attempt_answer.status_code == 200
    assert attempt_answer.json()["question"]["illustration"]["url"] == (
        "https://private.example/refreshed.png"
    )


def test_history_keyset_handles_identical_completion_times(client, play, fixed_data, database):
    from sqlalchemy import update

    from app.db import Record, utcnow

    headers, quiz_id, attempt = play
    first = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    another = client.post(
        "/v1/attempts", headers={**headers, "Idempotency-Key": "restart"}, json={"quizId": quiz_id}
    ).json()
    second = finish(client, headers, another["attemptId"], fixed_data)[-1]["recordId"]
    with database.begin() as db:
        db.execute(update(Record).values(completed_at=utcnow()))

    page1 = client.get("/v1/records", params={"limit": 1}, headers=headers).json()
    assert page1["items"][0]["recordId"] == max(first, second)
    page2 = client.get(
        "/v1/records", params={"limit": 1, "cursor": page1["nextCursor"]}, headers=headers
    ).json()
    assert page2["items"][0]["recordId"] == min(first, second)
    assert page2["nextCursor"] is None
    assert (
        client.get("/v1/records", params={"cursor": "?invalid"}, headers=headers).status_code == 422
    )


def test_summary_retry_is_private_and_can_only_be_accepted_once(
    client, play, fixed_data, database, login, settings
):
    from types import SimpleNamespace

    from app.db import RecordSummary
    from app.worker.ai import AIError
    from app.worker.queue import Worker

    headers, _, attempt = play
    record_id = finish(client, headers, attempt["attemptId"], fixed_data, wrong=True)[-1][
        "recordId"
    ]
    path = f"/v1/records/{record_id}/ai-summary/retry"
    with database.begin() as db:
        summary = db.get(RecordSummary, record_id)
        summary.status = "FAILED"
        summary.error_code = "PROVIDER_TIMEOUT"
        summary.error_message = "模型超时。"
        summary.error_retryable = True
        summary.call_count = 2
    failure = client.get(f"/v1/records/{record_id}", headers=headers).json()
    assert failure["aiSummary"]["error"]["retryable"]
    assert failure["correctCount"] == 11
    assert (
        client.post(
            path, headers={**login("device-123999"), "Idempotency-Key": "cross-user"}
        ).status_code
        == 404
    )
    key = {**headers, "Idempotency-Key": "first-retry"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(path, headers=key), range(2)))
    assert [result.status_code for result in results] == [202, 202]
    assert [result.json()["status"] for result in results] == ["QUEUED", "QUEUED"]
    with database() as db:
        summary = db.get(RecordSummary, record_id)
        assert summary.retry_count == 0
        assert summary.call_count == 2

    def reject(_snapshot):
        raise AIError("UNSUITABLE_CONTENT", "模型拒绝处理。", retryable=False)

    assert Worker(settings, database, SimpleNamespace(summarize=reject)).process_once()
    with database() as db:
        summary = db.get(RecordSummary, record_id)
        assert summary.retry_count == 1
        assert summary.call_count == 3
    assert client.post(path, headers=key).json()["status"] == "FAILED"
    assert client.post(path, headers={**headers, "Idempotency-Key": "new-retry"}).status_code == 409


def test_elapsed_summary_can_be_requeued_when_worker_was_offline(
    client, play, fixed_data, database
):
    from app.db import RecordSummary, utcnow

    headers, _, attempt = play
    record_id = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    with database.begin() as db:
        db.get(RecordSummary, record_id).expires_at = utcnow() - timedelta(seconds=1)
    record = client.get(f"/v1/records/{record_id}", headers=headers).json()
    assert record["aiSummary"]["status"] == "FAILED"
    assert record["aiSummary"]["error"]["retryable"]
    path = f"/v1/records/{record_id}/ai-summary/retry"
    assert (
        client.post(path, headers={**headers, "Idempotency-Key": "after-deadline"}).json()["status"]
        == "QUEUED"
    )


def test_summary_quota_does_not_consume_manual_retry_slot(
    client, play, fixed_data, database, settings
):
    from fastapi.testclient import TestClient

    from app.db import RateLimit, RecordSummary, utcnow
    from app.main import create_app

    headers, _, attempt = play
    record_id = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    with database.begin() as db:
        summary = db.get(RecordSummary, record_id)
        summary.status = "FAILED"
        summary.error_code = "RATE_LIMITED"
        summary.error_retryable = True
        now = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        db.add(
            RateLimit(
                key="summary:global", window_start=now, expires_at=now + timedelta(days=1), count=1
            )
        )
    constrained = settings.model_copy(update={"global_daily_summary_limit": 1})
    with TestClient(create_app(constrained, database)) as capped:
        response = capped.post(
            f"/v1/records/{record_id}/ai-summary/retry",
            headers={**headers, "Idempotency-Key": "when-full"},
        )
    assert response.status_code == 429
    with database() as db:
        summary = db.get(RecordSummary, record_id)
        assert summary.retry_count == 0
        assert summary.retry_key is None


def test_manual_retry_survives_quota_filled_after_enqueue(
    client, play, fixed_data, database, settings
):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from sqlalchemy import delete

    from app.db import RateLimit, Record, RecordSummary, utcnow
    from app.main import create_app
    from app.quota import reserve_summary_quota
    from app.worker.queue import Worker

    headers, _, attempt = play
    record_id = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    constrained = settings.model_copy(update={"global_daily_summary_limit": 1})
    with database.begin() as db:
        user_id = db.get(Record, record_id).user_id
        task = db.get(RecordSummary, record_id)
        task.status = "FAILED"
        task.error_code = "PROVIDER_TIMEOUT"
        task.error_retryable = True
        task.call_count = constrained.max_summary_calls - 1

    called = []
    item = {"text": "复习题目中的概念。", "questionIds": ["seasons-01"], "evidenceIds": []}

    def summarize(_snapshot):
        called.append(True)
        return {"knowledgeReview": [item], "mistakeNotes": [], "reviewSuggestions": [item]}

    worker = Worker(constrained, database, SimpleNamespace(summarize=summarize))
    path = f"/v1/records/{record_id}/ai-summary/retry"
    with TestClient(create_app(constrained, database)) as capped:
        assert capped.post(path, headers={**headers, "Idempotency-Key": "first"}).status_code == 202
        with database.begin() as db:
            reserve_summary_quota(db, user_id, utcnow(), constrained)
        assert worker.process_once()
        with database.begin() as db:
            task = db.get(RecordSummary, record_id)
            assert task.error_code == "RATE_LIMITED"
            assert task.retry_count == 0
            assert task.error_retryable
            assert task.call_count == constrained.max_summary_calls - 1
            assert not called
            db.execute(delete(RateLimit))
        assert (
            capped.post(path, headers={**headers, "Idempotency-Key": "first"}).json()["status"]
            == "FAILED"
        )
        assert capped.post(path, headers={**headers, "Idempotency-Key": "next"}).status_code == 202
        with database.begin() as db:
            reserve_summary_quota(db, user_id, utcnow(), constrained)
        assert worker.process_once()
        with database.begin() as db:
            db.execute(delete(RateLimit))
        # Replaying an older accepted key cannot re-enqueue an unpaid retry.
        assert (
            capped.post(path, headers={**headers, "Idempotency-Key": "first"}).json()["status"]
            == "FAILED"
        )
        assert capped.post(path, headers={**headers, "Idempotency-Key": "third"}).status_code == 202
        with database.begin() as db:
            task = db.get(RecordSummary, record_id)
            task.status = "RUNNING"
            task.lease_until = utcnow() - timedelta(seconds=1)
        assert worker.process_once()
    with database() as db:
        task = db.get(RecordSummary, record_id)
        assert (task.status, task.retry_count, task.call_count) == (
            "SUCCEEDED",
            1,
            constrained.max_summary_calls,
        )
    assert called == [True]


def test_takeaway_only_evidence_survives_quiz_cleanup_and_reaches_summary(
    client, play, fixed_data, database, settings
):
    from types import SimpleNamespace

    from app.db import Quiz
    from app.worker.queue import Worker

    headers, quiz_id, attempt = play
    with database.begin() as db:
        quiz = db.get(Quiz, quiz_id)
        source = {**quiz.evidence[0], "evidenceId": "takeaway-only"}
        quiz.evidence = [*quiz.evidence, source]
        quiz.content = {
            **quiz.content,
            "takeaways": [{"text": source["text"], "evidenceIds": [source["evidenceId"]]}],
        }

    record_id = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    with database.begin() as db:
        db.delete(db.get(Quiz, quiz_id))

    def summarize(snapshot):
        assert [evidence["evidenceId"] for evidence in snapshot["takeawayEvidence"]] == [
            "takeaway-only"
        ]
        note = {"text": "回顾地轴倾斜。", "questionIds": [], "evidenceIds": ["takeaway-only"]}
        return {"knowledgeReview": [note], "mistakeNotes": [], "reviewSuggestions": [note]}

    assert Worker(settings, database, SimpleNamespace(summarize=summarize)).process_once()
    result = client.get(f"/v1/records/{record_id}", headers=headers).json()
    assert result["aiSummary"]["status"] == "SUCCEEDED"
    assert result["takeawayEvidence"][0]["sourceUrl"] == source["sourceUrl"]
    assert result["takeawayEvidence"][0]["evidenceId"] == "takeaway-only"


@pytest.mark.parametrize("keep_quiz", [True, False])
def test_migration_backfills_takeaway_sources_from_retained_records(
    client, play, fixed_data, database, keep_quiz
):
    from alembic.config import Config

    from alembic import command
    from app.db import Quiz

    headers, quiz_id, attempt = play
    question_source_id = fixed_data["questions"][0]["evidenceIds"][0]
    with database.begin() as db:
        quiz = db.get(Quiz, quiz_id)
        source = next(item for item in quiz.evidence if item["evidenceId"] == question_source_id)
        snapshot_source = {**source, "evidenceId": "retained-quiz-only"}
        quiz.evidence = [*quiz.evidence, snapshot_source]
        quiz.content = {
            **quiz.content,
            "takeaways": [
                {"text": source["text"], "evidenceIds": [question_source_id, "retained-quiz-only"]}
            ],
        }
    record_id = finish(client, headers, attempt["attemptId"], fixed_data)[-1]["recordId"]
    if not keep_quiz:
        with database.begin() as db:
            db.delete(db.get(Quiz, quiz_id))

    config = Config(str(DATA.parents[2] / "alembic.ini"))
    with database.kw["bind"].begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0005_summary_retry_keys")
        command.upgrade(config, "head")

    result = client.get(f"/v1/records/{record_id}", headers=headers)
    expected = {question_source_id, "retained-quiz-only"} if keep_quiz else {question_source_id}
    assert {item["evidenceId"] for item in result.json()["takeawayEvidence"]} == expected


def test_latest_attempt_returns_progress_only_to_owner(client, play, login, fixed_data):
    headers, quiz_id, attempt = play
    path = f"/v1/quizzes/{quiz_id}/latest-attempt"
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.json()["attemptId"] == attempt["attemptId"]
    assert response.json()["answeredCount"] == 0
    question = fixed_data["questions"][0]
    choose(
        client,
        headers,
        attempt["attemptId"],
        question["questionId"],
        [question["correctOptionIds"][0]],
    )
    assert client.get(path, headers=headers).json()["answeredCount"] == 1
    assert client.get(path, headers=login("other-device-id")).status_code == 404
