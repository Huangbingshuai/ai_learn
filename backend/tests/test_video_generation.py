import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import GenerationJob, Quiz, utcnow
from app.worker import video_workflow
from app.worker.ai import AIError
from app.worker.quality import (
    Citation,
    GroundedReview,
    OptionReview,
    QuestionReview,
    TakeawayReview,
)
from app.worker.queue import Worker

FIXTURE = Path(__file__).parent / "fixtures" / "topics" / "fixed-seasons.json"
TRANSCRIPT_TEXT = (
    "地轴保持倾斜，地球沿着轨道绕太阳公转，因此不同季节中太阳照射的角度和白昼时长会发生变化。"
    "北半球夏季白昼通常更长，正午太阳高度也会更高；南北半球温带的季节大致相反。"
    "这些规律共同说明季节变化主要来自地轴倾斜与地球公转，而不是地球距离太阳远近的变化。"
)
VIDEO_URL = "https://www.bilibili.com/video/BV1xx411c7mD"
DOUYIN_URL = "https://v.douyin.com/abc123/"


class VideoAI:
    model = "test-video-model"

    def __init__(self):
        self.calls = []

    def assess_quiz_request(self, _topic, _source):
        return {"allowed": True, "reason": "NONE"}

    def assess_video_evidence(self, _question, _instruction, evidence):
        self.calls.append("assess_video_evidence")
        evidence_id = evidence[0]["evidenceId"]
        return {
            "isRelevant": True,
            "relevantEvidenceIds": [evidence_id],
            "supportedPoints": [
                {"point": "地轴倾斜和地球公转改变季节日照", "evidenceIds": [evidence_id]}
            ],
        }

    def generate_rag_grounded(self, topic, _count, *, maximum_questions):
        self.calls.append("generate_rag_grounded")
        assert maximum_questions == 24
        quiz = json.loads(FIXTURE.read_text(encoding="utf-8"))
        quiz["title"] = topic["title"]
        quiz["questions"] = deepcopy(quiz["questions"][:1])
        quiz["takeaways"] = deepcopy(quiz["takeaways"][:1])
        for item in [*quiz["questions"], *quiz["takeaways"]]:
            item["evidenceIds"] = [topic["evidence"][0]["evidenceId"]]
        return quiz

    def review_grounded(self, topic, quiz):
        self.calls.append("review_grounded")
        evidence = topic["evidence"][0]
        citation = Citation(evidenceId=evidence["evidenceId"], quote=evidence["text"][:80])
        questions = []
        for question in quiz["questions"]:
            correct = set(question["correctOptionIds"])
            questions.append(
                QuestionReview(
                    questionId=question["questionId"],
                    learningValue=True,
                    unambiguous=True,
                    options=[
                        OptionReview(
                            optionId=option["optionId"],
                            status="supported" if option["optionId"] in correct else "excluded",
                            reason="视频片段提供了核对该选项的依据。",
                            citations=[citation],
                        )
                        for option in question["options"]
                    ],
                )
            )
        return GroundedReview(
            questions=questions,
            takeaways=[TakeawayReview(index=0, citations=[citation])],
        )


@pytest.mark.parametrize("use_asr", [False, True], ids=["subtitle", "asr"])
def test_video_generation_routes_subtitle_and_asr_through_isolated_graph(
    client, database, login, settings, monkeypatch, use_asr
):
    headers = {**login(), "Idempotency-Key": f"video-{use_asr}"}
    submitted = client.post("/v1/generation-jobs", json={"topic": VIDEO_URL}, headers=headers)
    assert submitted.status_code == 202
    job_id = submitted.json()["jobId"]
    metadata = {
        "title": "四季成因讲解",
        "duration": 20.0,
        "subtitles": {} if use_asr else {"zh-Hans": [{"ext": "vtt", "url": "https://captions.example/video.vtt"}]},
        "automatic_captions": {},
    }
    extract_calls = []

    def extract(_url, *, audio=False, **_kwargs):
        extract_calls.append(audio)
        return {**metadata, **({"_audio_bytes": b"mock-audio"} if audio else {})}

    monkeypatch.setattr(video_workflow, "resolve_video_redirects", lambda url: url)
    monkeypatch.setattr(video_workflow, "extract_public_video", extract)
    monkeypatch.setattr(
        video_workflow,
        "fetch_public_bytes",
        lambda *_args, **_kwargs: (
            "WEBVTT\n\n00:00:01.000 --> 00:00:10.000\n" + TRANSCRIPT_TEXT
        ).encode(),
    )
    transcribe_calls = []

    def transcribe(_worker, _claim, audio, _metadata, _video):
        transcribe_calls.append(audio)
        return [{"start": 1.0, "end": 10.0, "text": TRANSCRIPT_TEXT}]

    monkeypatch.setattr(video_workflow, "transcribe_audio", transcribe)
    ai = VideoAI()
    worker = Worker(settings, database, ai, search=object())

    assert worker.process_once()

    with database() as session:
        job = session.get(GenerationJob, job_id)
        quiz = session.scalar(select(Quiz).where(Quiz.job_id == job_id))
        assert job.status == "SUCCEEDED"
        assert job.source == "VIDEO"
        assert quiz is not None
        assert len(quiz.content["questions"]) == 1
        assert quiz.evidence[0]["sourceType"] == ("video_asr" if use_asr else "video_subtitle")
        assert quiz.evidence[0]["startTime"] == 1.0
        assert quiz.evidence[0]["endTime"] == 10.0
        assert quiz.evidence[0]["sourceUrl"] == VIDEO_URL
        # Successful jobs clear transient checkpoints after publishing the evidence-backed quiz.
        assert job.checkpoint is None

    assert ai.calls == ["assess_video_evidence", "generate_rag_grounded", "review_grounded"]
    assert extract_calls == [False, True] if use_asr else extract_calls == [False]
    assert transcribe_calls == [b"mock-audio"] if use_asr else transcribe_calls == []


def test_video_asr_pending_past_job_deadline_fails_instead_of_rescheduling(
    client, database, login, settings, monkeypatch
):
    submitted = client.post(
        "/v1/generation-jobs",
        json={"topic": VIDEO_URL},
        headers={**login(), "Idempotency-Key": "video-asr-deadline"},
    )
    assert submitted.status_code == 202
    job_id = submitted.json()["jobId"]
    with database.begin() as session:
        job = session.get(GenerationJob, job_id)
        job.expires_at = utcnow() + timedelta(seconds=5)
        job.checkpoint = {
            **job.checkpoint,
            "videoMetadata": {"url": VIDEO_URL, "title": "测试视频", "duration": 20.0},
            "videoAsrTaskId": "task-pending",
            "videoAudioObjectKey": "video-asr/job/audio",
        }

    monkeypatch.setattr(video_workflow, "resolve_video_redirects", lambda url: url)
    monkeypatch.setattr(
        video_workflow,
        "extract_public_video",
        lambda *_args, **_kwargs: {
            "title": "测试视频",
            "duration": 20.0,
            "subtitles": {},
            "automatic_captions": {},
        },
    )

    def pending(*_args, **_kwargs):
        raise AIError("VIDEO_ASR_PENDING", "转写仍在排队。", True)

    monkeypatch.setattr(video_workflow, "transcribe_audio", pending)
    worker = Worker(settings, database, VideoAI(), search=object())
    assert worker.process_once()

    with database() as session:
        job = session.get(GenerationJob, job_id)
        assert job.status == "FAILED"
        assert job.error_code == "VIDEO_ASR_PENDING"
        assert job.checkpoint is None


def test_alapi_transcript_task_is_submitted_once_then_polled_and_used(
    client, database, login, settings, monkeypatch
):
    from pydantic import SecretStr

    settings.alapi_token = SecretStr("test-alapi-token")
    submitted = client.post(
        "/v1/generation-jobs",
        json={"topic": DOUYIN_URL},
        headers={**login(), "Idempotency-Key": "video-alapi-poll"},
    )
    assert submitted.status_code == 202
    job_id = submitted.json()["jobId"]
    submit_calls = []
    poll_calls = []

    def submit(url, token):
        submit_calls.append((url, token))
        return {"task_id": "alapi-task-1", "status": "processing", "title": "口播课程", "duration": "20"}

    def poll(task_id, token):
        poll_calls.append((task_id, token))
        return {
            "task_id": task_id,
            "status": "success",
            "title": "口播课程",
            "duration": "20",
            "text": TRANSCRIPT_TEXT,
            "sentences": [
                {"begin_time": "1000", "end_time": "10000", "text": TRANSCRIPT_TEXT}
            ],
        }

    monkeypatch.setattr(video_workflow, "submit_alapi_video_transcript", submit)
    monkeypatch.setattr(video_workflow, "poll_alapi_video_transcript", poll)
    monkeypatch.setattr(
        video_workflow,
        "resolve_video_redirects",
        lambda _url: pytest.fail("ALAPI must receive the share URL without local redirect resolution"),
    )
    monkeypatch.setattr(
        video_workflow,
        "extract_public_video",
        lambda *_args, **_kwargs: pytest.fail("ALAPI returns the transcript; no media extraction is needed"),
    )

    worker = Worker(settings, database, VideoAI(), search=object())
    assert worker.process_once()  # Submit creates one async transcript task.
    with database.begin() as session:
        job = session.get(GenerationJob, job_id)
        assert job.status == "QUEUED"
        assert job.error_code == "VIDEO_ASR_PENDING"
        assert job.checkpoint["videoAlapiTaskId"] == "alapi-task-1"
        job.next_run_at = utcnow() - timedelta(seconds=1)

    assert worker.process_once()  # Poll the existing task and generate from its transcript.
    with database() as session:
        job = session.get(GenerationJob, job_id)
        quiz = session.scalar(select(Quiz).where(Quiz.job_id == job_id))
        assert job.status == "SUCCEEDED"
        assert quiz is not None
        assert quiz.evidence[0]["sourceType"] == "video_asr"
        assert quiz.evidence[0]["startTime"] == 1.0
        assert quiz.evidence[0]["endTime"] == 10.0
        assert quiz.evidence[0]["sourceUrl"] == DOUYIN_URL
        assert job.checkpoint is None
    assert submit_calls == [(DOUYIN_URL, "test-alapi-token")]
    assert poll_calls == [("alapi-task-1", "test-alapi-token")]
