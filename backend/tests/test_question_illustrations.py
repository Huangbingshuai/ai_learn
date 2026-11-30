from __future__ import annotations

import struct
import threading
import time
import zlib
from contextlib import nullcontext

import pytest

from app.api.attempts import (
    AnswerReceipt,
    QuestionView,
    _attach_receipt_illustration,
    _receipt_snapshot,
)
from app.config import Settings
from app.quota import QuotaReached
from app.services import question_illustrations as illustration_service
from app.services.mistakes import _question_snapshot_from_receipt
from app.worker import question_illustrations as illustration_worker
from app.worker.ai import AIError, _IllustrationSelection


def _png(width: int = 1, height: int = 1, color_type: int = 6) -> bytes:
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    row = b"\x00" + bytes(width * channels)

    def chunk(kind: bytes, content: bytes) -> bytes:
        return (
            struct.pack(">I", len(content))
            + kind
            + content
            + struct.pack(">I", zlib.crc32(kind + content) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def _ready_settings(**overrides) -> Settings:
    return Settings(
        dashscope_api_key="dash-test-key",
        question_illustration_oss_endpoint="https://oss-cn-test.aliyuncs.com",
        question_illustration_oss_bucket="illustrations-test",
        question_illustration_oss_access_key_id="oss-test-id",
        question_illustration_oss_access_key_secret="oss-test-secret",
        **overrides,
    )


class _Worker:
    def __init__(self, settings: Settings, selected: dict):
        self.settings = settings
        self.ai = _Selector(selected)
        self.sessions = self

    def begin(self):
        return nullcontext(object())

    def _extend_lease(self, claim, seconds):
        return None


class _Selector:
    def __init__(self, result: dict):
        self.result = result

    def select_question_illustrations(self, quiz: dict, maximum: int) -> dict:
        return self.result


def _quiz(count: int = 4) -> dict:
    return {
        "title": "示例",
        "takeaways": [],
        "questions": [
            {
                "questionId": f"q{i:02}",
                "type": "judge",
                "stem": f"题目{i}",
                "options": [],
                "correctOptionIds": ["A"],
                "explanation": "解释",
                "evidenceIds": ["e1"],
            }
            for i in range(1, count + 1)
        ],
    }


def test_illustration_service_is_ready_only_with_storage_and_provider_configured():
    unconfigured = Settings(
        dashscope_api_key="",
        question_illustration_oss_endpoint="",
        question_illustration_oss_bucket="",
        question_illustration_oss_access_key_id="",
        question_illustration_oss_access_key_secret="",
    )
    assert unconfigured.question_illustration_ready is False
    assert unconfigured.question_illustration_max_ratio == 0.5
    assert _ready_settings().question_illustration_ready is True
    with pytest.raises(ValueError):
        _ready_settings(question_illustration_max_ratio=0)
    with pytest.raises(ValueError):
        _ready_settings(question_illustration_max_ratio=1.01)


@pytest.mark.parametrize("color_type", [0, 2, 4, 6])
def test_validate_png_accepts_supported_decoded_pngs(color_type: int):
    assert illustration_worker._validate_png(_png(color_type=color_type)) == (1, 1)


def test_validate_png_rejects_corrupt_or_oversized_output():
    valid = _png()
    corrupt = valid[:-5] + bytes([valid[-5] ^ 0xFF]) + valid[-4:]
    assert illustration_worker._validate_png(corrupt) is None
    assert illustration_worker._validate_png(b"not an image") is None
    assert illustration_worker._validate_png(_png(3000, 3000)) is None


def test_enrich_quiz_fails_closed_for_unknown_ids_and_caps_per_quiz(monkeypatch):
    settings = _ready_settings(question_illustration_max_ratio=0.5)
    worker = _Worker(
        settings,
        {
            "choices": [
                {
                    "questionId": "q01",
                    "visualBrief": "A clear visual representation of a structure",
                },
                {
                    "questionId": "unknown",
                    "visualBrief": "A clear visual representation of a structure",
                },
                {"questionId": "q02", "visualBrief": "A clear visual representation of a process"},
                {"questionId": "q03", "visualBrief": "A clear visual representation of a process"},
            ]
        },
    )
    generated: list[str] = []

    def generate(_worker, _settings, _prompt, object_key):
        generated.append(object_key)
        return {"objectKey": object_key, "mimeType": "image/png", "width": 1, "height": 1}

    monkeypatch.setattr(illustration_worker, "_generate_one", generate)
    result = illustration_worker.enrich_quiz(
        worker, type("Claim", (), {"row_id": "b3ee292e-f79f-4b68-a1ed-54136cc21a54"})(), _quiz()
    )

    assert len(generated) == 2
    assert result["questions"][0]["illustration"]["objectKey"].endswith("/q01.png")
    assert result["questions"][1]["illustration"]["objectKey"].endswith("/q02.png")
    assert "illustration" not in result["questions"][2]


def test_enrich_quiz_skips_all_images_when_selection_fails():
    worker = _Worker(_ready_settings(), {})

    def fail(_quiz, _maximum):
        raise AIError("PROVIDER_TIMEOUT", "timeout", True)

    worker.ai.select_question_illustrations = fail
    result = illustration_worker.enrich_quiz(worker, object(), _quiz())
    assert all("illustration" not in question for question in result["questions"])


def test_enrich_quiz_uses_configured_concurrency_cap(monkeypatch):
    settings = _ready_settings(question_illustration_concurrency=2)
    choices = [
        {"questionId": f"q{i:02}", "visualBrief": "A clear visual representation of a process"}
        for i in range(1, 5)
    ]
    worker = _Worker(settings, {"choices": choices})
    lock = threading.Lock()
    active = maximum_active = 0

    def generate(_worker, _settings, _prompt, object_key):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return {"objectKey": object_key, "mimeType": "image/png", "width": 1, "height": 1}

    monkeypatch.setattr(illustration_worker, "_generate_one", generate)
    illustration_worker.enrich_quiz(
        worker, type("Claim", (), {"row_id": "b3ee292e-f79f-4b68-a1ed-54136cc21a54"})(), _quiz()
    )
    assert maximum_active == 2


def test_illustration_cap_scales_with_variable_quiz_size(monkeypatch):
    settings = _ready_settings(question_illustration_max_ratio=0.5)
    quiz = _quiz(20)
    choices = [
        {
            "questionId": question["questionId"],
            "visualBrief": "A clear visual representation of a process",
        }
        for question in quiz["questions"]
    ]
    worker = _Worker(settings, {"choices": choices})
    generated: list[str] = []

    def generate(_worker, _settings, _prompt, object_key):
        generated.append(object_key)
        return {"objectKey": object_key, "mimeType": "image/png", "width": 1, "height": 1}

    monkeypatch.setattr(illustration_worker, "_generate_one", generate)
    result = illustration_worker.enrich_quiz(
        worker, type("Claim", (), {"row_id": "b3ee292e-f79f-4b68-a1ed-54136cc21a54"})(), quiz
    )

    assert len(generated) == 10
    assert sum("illustration" in question for question in result["questions"]) == 10
    assert len(_IllustrationSelection.model_validate({"choices": choices}).choices) == 20


def test_unexpected_single_image_error_does_not_drop_other_quiz_images(monkeypatch):
    settings = _ready_settings()
    worker = _Worker(
        settings,
        {
            "choices": [
                {"questionId": "q01", "visualBrief": "A clear visual representation of a process"},
                {
                    "questionId": "q02",
                    "visualBrief": "A clear visual representation of a structure",
                },
            ]
        },
    )

    def generate(_worker, _settings, _prompt, object_key):
        if object_key.endswith("/q01.png"):
            raise RuntimeError("provider SDK specific failure")
        return {"objectKey": object_key, "mimeType": "image/png", "width": 1, "height": 1}

    monkeypatch.setattr(illustration_worker, "_generate_one", generate)
    result = illustration_worker.enrich_quiz(
        worker, type("Claim", (), {"row_id": "b3ee292e-f79f-4b68-a1ed-54136cc21a54"})(), _quiz()
    )

    assert "illustration" not in result["questions"][0]
    assert result["questions"][1]["illustration"]["objectKey"].endswith("/q02.png")


def test_generate_one_stores_only_valid_png_as_private_object(monkeypatch):
    settings = _ready_settings()
    monkeypatch.setattr(illustration_worker, "_reserve_request", lambda *_args: True)
    monkeypatch.setattr(
        illustration_worker,
        "_image_url_for_prompt",
        lambda *_args: "https://image.example/result.png",
    )
    monkeypatch.setattr(illustration_worker, "fetch_public_bytes", lambda *_args, **_kwargs: _png())

    class Bucket:
        def put_object(self, key, data, headers):
            self.key, self.data, self.headers = key, data, headers

    bucket = Bucket()
    monkeypatch.setattr(illustration_worker, "illustration_bucket", lambda _settings: bucket)
    result = illustration_worker._generate_one(
        _Worker(settings, {}),
        settings,
        "A clear visual representation of a cell structure",
        "question-illustrations/b3ee292e-f79f-4b68-a1ed-54136cc21a54/q01.png",
    )

    assert result["objectKey"].endswith("/q01.png")
    assert bucket.headers["x-oss-object-acl"] == "private"
    assert bucket.headers["Content-Type"] == "image/png"


def test_image_provider_async_task_is_polled_and_returns_temporary_url(monkeypatch):
    settings = _ready_settings(
        question_illustration_timeout_seconds=10, question_illustration_poll_seconds=1
    )
    requests: list[tuple[str, dict]] = []
    statuses = iter(["RUNNING", "SUCCEEDED"])

    class Response:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self.body

    class Client:
        def __init__(self, **_kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return Response({"output": {"task_id": "task-123"}})

        def get(self, url, **kwargs):
            requests.append((url, kwargs))
            status = next(statuses)
            output = {"task_status": status}
            if status == "SUCCEEDED":
                output["choices"] = [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "图像生成完成"},
                                {"type": "image", "image": "https://result.example/image.png"},
                            ]
                        }
                    }
                ]
            return Response({"output": output})

    monkeypatch.setattr(illustration_worker.httpx, "Client", Client)
    monkeypatch.setattr(illustration_worker.time, "sleep", lambda _seconds: None)
    result = illustration_worker._image_url_for_prompt(settings, "教育插图")
    assert result == "https://result.example/image.png"
    assert requests[0][1]["headers"]["X-DashScope-Async"] == "enable"
    assert requests[0][1]["json"]["model"] == "qwen-image-3.0"
    assert requests[0][1]["json"]["input"]["messages"] == [
        {"role": "user", "content": [{"text": "教育插图"}]}
    ]
    assert requests[0][1]["json"]["parameters"] == {"size": "1024*1024", "n": 1}
    assert requests[-1][0].endswith("/api/v1/tasks/task-123")


def test_image_provider_task_timeout_fails_softly(monkeypatch):
    settings = _ready_settings(
        question_illustration_timeout_seconds=10, question_illustration_poll_seconds=10
    )
    current = 0.0

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"output": {"task_id": "task-123", "task_status": "RUNNING"}}

    class Client:
        def __init__(self, **_kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            return Response()

        def get(self, *_args, **_kwargs):
            return Response()

    def sleep(seconds):
        nonlocal current
        current += seconds

    monkeypatch.setattr(illustration_worker.httpx, "Client", Client)
    monkeypatch.setattr(illustration_worker.time, "sleep", sleep)
    monkeypatch.setattr(illustration_worker.time, "monotonic", lambda: current)
    with pytest.raises(TimeoutError):
        illustration_worker._image_url_for_prompt(settings, "教育插图")


def test_global_image_rate_limit_exhaustion_skips_optional_generation(monkeypatch):
    settings = _ready_settings()
    worker = _Worker(settings, {})

    def exhausted(*_args, **_kwargs):
        raise QuotaReached

    monkeypatch.setattr(illustration_worker, "reserve_quota", exhausted)
    assert illustration_worker._reserve_request(worker, settings) is False


def test_public_illustration_signs_only_internal_private_keys(monkeypatch):
    settings = _ready_settings()

    class Bucket:
        def sign_url(self, method, key, expires, slash_safe):
            assert method == "GET"
            assert key.endswith("/q01.png")
            assert expires == 3600
            return "https://private.example/image?signature=short-lived"

    monkeypatch.setattr(illustration_service, "illustration_bucket", lambda _settings: Bucket())
    reference = {
        "objectKey": "question-illustrations/b3ee292e-f79f-4b68-a1ed-54136cc21a54/q01.png",
        "width": 1,
        "height": 1,
    }
    assert illustration_service.public_illustration(settings, reference)["url"].startswith(
        "https://"
    )
    assert (
        illustration_service.public_illustration(settings, {"objectKey": "private/other.png"})
        is None
    )


def test_receipt_snapshots_keep_object_key_but_not_expiring_signed_url(monkeypatch):
    settings = _ready_settings()
    reference = {
        "objectKey": "question-illustrations/b3ee292e-f79f-4b68-a1ed-54136cc21a54/q01.png",
        "mimeType": "image/png",
        "width": 1,
        "height": 1,
    }
    question = {
        "questionId": "q01",
        "type": "judge",
        "stem": "题目",
        "options": [],
        "index": 0,
        "aiGenerated": True,
        "illustration": reference,
    }
    receipt = AnswerReceipt(
        question=QuestionView(**{**question, "illustration": None}),
        selectedOptionIds=["A"],
        correctOptionIds=["A"],
        isCorrect=True,
        explanation="解释",
        evidence=[],
        answeredCount=1,
        totalQuestions=1,
    )
    stored = _receipt_snapshot(receipt, question)
    assert stored["question"]["illustrationRef"] == reference
    assert stored["question"]["illustration"] is None

    monkeypatch.setattr(
        "app.api.attempts.public_illustration",
        lambda _settings, _reference: {
            "url": "https://private.example/fresh",
            "mimeType": "image/png",
        },
    )
    projected = _attach_receipt_illustration(receipt, stored, settings)
    assert projected.question.illustration.url == "https://private.example/fresh"
    assert (
        _question_snapshot_from_receipt(
            {
                **stored,
                "question": {**stored["question"], "aiGenerated": True},
                "evidence": [],
            }
        )["illustration"]
        == reference
    )


def test_legacy_receipt_without_illustration_remains_readable():
    receipt = AnswerReceipt.model_validate(
        {
            "question": {
                "questionId": "q01",
                "type": "judge",
                "stem": "题目",
                "options": [],
                "index": 0,
                "aiGenerated": False,
            },
            "selectedOptionIds": ["A"],
            "correctOptionIds": ["A"],
            "isCorrect": True,
            "explanation": "解释",
            "evidence": [],
            "answeredCount": 1,
            "totalQuestions": 1,
        }
    )
    assert receipt.question.illustration is None
