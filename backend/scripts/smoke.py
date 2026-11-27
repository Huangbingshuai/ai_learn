"""Exercise the real AI pipeline through a local API and its worker."""

import argparse
import json
import os
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.db import GenerationJob, GenerationModelCall, Quiz, make_session_factory

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIAGNOSTICS = (
    ROOT / "openspec" / "changes" / "retain-passing-quiz-questions" / "real-test.json"
)


def request(client, method, path, *, idempotent=False, **kwargs):
    headers = {"Idempotency-Key": uuid4().hex} if idempotent else None
    response = client.request(method, path, headers=headers, **kwargs)
    if not response.is_success:
        error = response.json()
        raise RuntimeError(
            f"{method} {path}: {response.status_code} {error.get('code', 'UNKNOWN')}"
        )
    return response.json()


def wait_for(client, path, timeout, field=None):
    started = monotonic()
    until = monotonic() + timeout
    previous = None
    while monotonic() < until:
        result = request(client, "GET", path)
        job = result[field] if field else result
        state = (job["status"], job.get("phase"))
        if state != previous:
            print(f"已等 {monotonic() - started:.0f} 秒，当前状态：{state}", flush=True)
            previous = state
        if job["status"] == "SUCCEEDED":
            return result
        if job["status"] == "FAILED":
            error = job.get("error") or {}
            raise RuntimeError(f"AI task failed: {error.get('code')} ({error.get('requestId')})")
        sleep(2)
    raise TimeoutError(f"AI task did not finish before local timeout: {path}")


def diagnostic_snapshot(job_id, topic):
    schema = os.getenv("QINGZHI_DIAGNOSTICS_SCHEMA")
    database_url = os.getenv("QINGZHI_TEST_DATABASE_URL") or Settings().database_url
    if schema:
        engine = create_engine(
            database_url,
            connect_args={"options": f"-csearch_path={schema}"},
            hide_parameters=True,
        )
        sessions = sessionmaker(engine, expire_on_commit=False)
    else:
        sessions = make_session_factory(database_url)
        engine = sessions.kw["bind"]
    try:
        with sessions() as session:
            job = session.get(GenerationJob, job_id)
            if job is None:
                raise RuntimeError("Generation job disappeared before diagnostics export")
            quiz = session.scalar(select(Quiz).where(Quiz.job_id == job_id))
            calls = session.scalars(
                select(GenerationModelCall)
                .where(GenerationModelCall.job_id == job_id)
                .order_by(GenerationModelCall.call_number)
            ).all()
            return {
                "jobId": job.id,
                "topic": topic,
                "status": job.status,
                "questionCount": len(quiz.content["questions"]) if quiz else 0,
                "errorCode": job.error_code,
                "reviewRounds": job.review_diagnostics or [],
                "modelCalls": [
                    {
                        "callNumber": call.call_number,
                        "stage": call.stage,
                        "provider": call.provider,
                        "model": call.model,
                        "status": call.status,
                        "durationMs": call.duration_ms,
                        "inputTokens": call.input_tokens,
                        "cachedInputTokens": call.cached_input_tokens,
                        "outputTokens": call.output_tokens,
                    }
                    for call in calls
                ],
                "searchSummary": job.search_summary or {"batchCount": job.search_count},
                "containsRawSourceText": False,
            }
    finally:
        engine.dispose()


def append_diagnostic(path, item):
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(path.read_text()) if path.exists() else []
    if not isinstance(existing, list):
        raise TypeError("Diagnostics export must contain a JSON array")
    existing.append(item)
    path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n")


def run_topic(client, topic, timeout, *, expect_saved=False, diagnostics_path=DEFAULT_DIAGNOSTICS):
    job = request(client, "POST", "/v1/generation-jobs", json={"topic": topic}, idempotent=True)
    print(f"{topic} 生成任务已提交 {job['jobId']}", flush=True)
    try:
        generated = wait_for(client, f"/v1/generation-jobs/{job['jobId']}", timeout)
    except Exception:
        append_diagnostic(diagnostics_path, diagnostic_snapshot(job["jobId"], topic))
        raise
    append_diagnostic(diagnostics_path, diagnostic_snapshot(job["jobId"], topic))
    if expect_saved:
        saved = request(client, "GET", "/v1/topics")["items"]
        assert (
            sum(
                item["title"] == generated["topicTitle"] and item["art"] == "topic"
                for item in saved
            )
            == 1
        )
    attempt = request(
        client, "POST", "/v1/attempts", json={"quizId": generated["quizId"]}, idempotent=True
    )
    path = f"/v1/attempts/{attempt['attemptId']}"
    receipts = []
    types = set()
    total_questions = attempt["totalQuestions"]
    assert 6 <= total_questions <= 12
    for index in range(total_questions):
        question = attempt["question"]
        assert question["index"] == index and question["aiGenerated"]
        assert "correctOptionIds" not in question and "explanation" not in question
        types.add(question["type"])
        selected = [question["options"][0]["optionId"]]
        receipt_path = f"{path}/answers/{question['questionId']}"
        receipt = request(client, "PUT", receipt_path, json={"selectedOptionIds": selected})
        assert receipt["answeredCount"] == index + 1 and receipt["explanation"]
        assert receipt["evidence"] and all(
            evidence["sourceUrl"].startswith("https://") for evidence in receipt["evidence"]
        )
        if index == 0:
            changed = [question["options"][1]["optionId"]]
            replay = request(client, "PUT", receipt_path, json={"selectedOptionIds": changed})
            # The answer itself is idempotent, while this transient flag is true only
            # on the request that first settles the coin reward.
            assert replay["answeredCount"] == receipt["answeredCount"]
            assert replay["isCorrect"] == receipt["isCorrect"]
            assert replay["explanation"] == receipt["explanation"]
            assert replay["recordId"] == receipt["recordId"]
            assert replay["coinSettlementNew"] is False
        receipts.append(receipt)
        if index < total_questions - 1:
            assert receipt["recordId"] is None
            attempt = request(client, "GET", path)

    if total_questions == 12:
        assert types == {"single", "multi", "judge"}
    sources = {evidence["sourceUrl"] for receipt in receipts for evidence in receipt["evidence"]}
    print(f"{topic} 引用来源：{'，'.join(sorted(sources))}", flush=True)
    record_id = receipts[-1]["recordId"]
    record_path = f"/v1/records/{record_id}"
    basic = request(client, "GET", record_path)
    score = sum(receipt["isCorrect"] for receipt in receipts)
    assert basic["totalQuestions"] == total_questions and basic["correctCount"] == score
    assert basic["takeaways"] and len(basic["answers"]) == total_questions
    print(f"{topic} 完成 {total_questions} 题，答对 {score} 题；开始等待真实总结", flush=True)
    complete = wait_for(client, record_path, timeout, field="aiSummary")
    summary = complete["aiSummary"]["content"]
    assert summary["knowledgeReview"] and summary["reviewSuggestions"]
    wrong_ids = {
        receipt["question"]["questionId"] for receipt in receipts if not receipt["isCorrect"]
    }
    assert bool(summary["mistakeNotes"]) is bool(wrong_ids)
    assert all(set(note["questionIds"]) <= wrong_ids for note in summary["mistakeNotes"])
    assert any(
        item["recordId"] == record_id for item in request(client, "GET", "/v1/records")["items"]
    )
    print(f"{topic} 真实出题、作答、总结、历史回看通过", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--topic", action="append", required=True)
    parser.add_argument("--timeout", type=float, default=720)
    parser.add_argument("--expect-saved-topic", action="store_true")
    parser.add_argument("--diagnostics-out", type=Path, default=DEFAULT_DIAGNOSTICS)
    args = parser.parse_args()
    with httpx.Client(base_url=args.api, timeout=15, trust_env=False) as client:
        session = request(client, "POST", "/v1/dev/auth", json={"deviceId": f"smoke-{uuid4().hex}"})
        client.headers["Authorization"] = f"Bearer {session['accessToken']}"
        for topic in args.topic:
            run_topic(
                client,
                topic,
                args.timeout,
                expect_saved=args.expect_saved_topic,
                diagnostics_path=args.diagnostics_out,
            )


if __name__ == "__main__":
    main()
