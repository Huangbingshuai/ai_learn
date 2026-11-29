import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.domain.quizzes import MAX_WHOLE_DOCUMENT_QUESTIONS
from app.worker import video_workflow
from app.worker.ai import AIError
from app.worker.queue import Worker

FIXTURES = Path(__file__).parent / "fixtures" / "topics" / "fixed-seasons.json"


class FakeWorker:
    def __init__(self, *, checkpoint=None):
        self.settings = Settings(_env_file=None, app_env="development")
        self.saved = dict(checkpoint or {})
        self.calls = []
        self.ai = self

    def generate_rag_grounded(self, *_args, **_kwargs):
        raise AssertionError("model operation should be captured by _model_call")

    def _checkpoint(self, _claim):
        return dict(self.saved)

    def _update_checkpoint(self, _claim, **values):
        self.saved.update(values)

    def _model_call(self, _claim, operation, *args, operation_kwargs=None, **kwargs):
        self.calls.append((operation.__name__, args, operation_kwargs, kwargs))
        return {"questions": [], "takeaways": []}

    def _validate_structure(self, topic, raw, **kwargs):
        return Worker._validate_structure(self, topic, raw, **kwargs)


def runtime(worker):
    return SimpleNamespace(context=SimpleNamespace(worker=worker, claim=object()))


def test_video_graph_contains_only_video_nodes():
    names = set(video_workflow.VIDEO_GENERATION_GRAPH.get_graph().nodes)

    assert names == {
        "__start__",
        "prepare_bilibili_video",
        "prepare_douyin_video",
        "prepare_kuaishou_video",
        "prepare_xiaohongshu_video",
        "unsupported_video_source",
        "assess_video_evidence",
        "generate_video_quiz",
        "validate_and_review_video",
        "__end__",
    }


def test_video_evidence_binds_source_and_timestamp_range():
    evidence = video_workflow._evidence(
        {"title": "示例视频", "url": "https://www.douyin.com/video/123"},
        [{"start": 61.25, "end": 72.5, "text": "地球绕太阳公转时，地轴大致保持同一方向。"}],
        "video_asr",
    )

    assert evidence == [
        {
            "evidenceId": "v001",
            "sourceTitle": "示例视频",
            "sourceType": "video_asr",
            "sourceOrganization": "音轨转写",
            "sourceUrl": "https://www.douyin.com/video/123",
            "location": "01:01–01:12",
            "startTime": 61.25,
            "endTime": 72.5,
            "text": "地球绕太阳公转时，地轴大致保持同一方向。",
        }
    ]


@pytest.mark.parametrize("point_count, expected_count", [(2, 2), (30, MAX_WHOLE_DOCUMENT_QUESTIONS)])
def test_video_question_count_tracks_evidence_and_caps_at_limit(
    point_count, expected_count
):
    worker = FakeWorker()
    topic = {"learningPoints": [{"point": str(i)} for i in range(point_count)]}

    result = video_workflow.generate_video_quiz(
        {"topic": topic}, runtime(worker)
    )

    assert result["candidate"] == {"questions": [], "takeaways": []}
    assert worker.calls[0][0] == "generate_rag_grounded"
    assert worker.calls[0][1][1] == expected_count
    assert worker.calls[0][2] == {"maximum_questions": MAX_WHOLE_DOCUMENT_QUESTIONS}


def test_video_question_generation_rejects_zero_supported_points():
    worker = FakeWorker()

    with pytest.raises(AIError) as error:
        video_workflow.generate_video_quiz(
            {"topic": {"learningPoints": []}}, runtime(worker)
        )

    assert error.value.code == "VIDEO_EVIDENCE_INSUFFICIENT"
    assert worker.calls == []


def test_video_candidate_cannot_cite_evidence_from_another_source():
    raw = json.loads(FIXTURES.read_text(encoding="utf-8"))
    topic = {
        "title": "视频主题",
        "scope": "视频中的知识",
        "evidence": [
            {
                "evidenceId": "v001",
                "text": "地轴倾斜与地球公转共同造成季节性日照变化。",
                "sourceTitle": "示例视频",
                "sourceType": "video_subtitle",
                "sourceUrl": "https://www.bilibili.com/video/BV1xx",
                "startTime": 0,
                "endTime": 8,
            }
        ],
    }
    question = raw["questions"][0]
    question["evidenceIds"] = ["foreign-evidence"]
    takeaway = {"text": "地轴倾斜与地球公转共同造成季节性日照变化。", "evidenceIds": ["v001"]}
    worker = FakeWorker()

    with pytest.raises(AIError) as error:
        video_workflow.validate_and_review_video(
            {
                "topic": topic,
                "candidate": {"title": "视频主题", "questions": [question], "takeaways": [takeaway]},
            },
            runtime(worker),
        )

    assert error.value.code == "VIDEO_QUALITY_FAILED"
