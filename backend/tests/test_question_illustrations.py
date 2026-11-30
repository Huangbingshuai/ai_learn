from __future__ import annotations

import struct
import threading
import time
import zlib
from contextlib import nullcontext

import pytest

from app.api.attempts import (
    AnswerReceipt,
    QuestionIllustrationView,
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


def _choice(question_id: str, concept: str = "水分在植物体内的运输") -> dict:
    return {
        "questionId": question_id,
        "subject": "生物",
        "coreConcept": concept,
        "visualForm": "以自然观察插画表现植物器官与水分运动关系",
        "factualAnchors": ["水分沿植物体内的导管运输"],
        "exclusions": ["不添加题目未说明的植物种类或答案标记"],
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
                _choice("q01", "植物根、茎、叶之间的水分运输关系"),
                _choice("unknown"),
                _choice("q02"),
                _choice("q03"),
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


def test_enrich_quiz_omits_ambiguous_visual_direction_and_keeps_questions():
    quiz = _quiz()
    worker = _Worker(_ready_settings(), {"choices": []})
    result = illustration_worker.enrich_quiz(worker, object(), quiz)
    assert result is quiz
    assert all("illustration" not in question for question in result["questions"])


def test_enrich_quiz_omits_unfounded_visual_direction_without_dropping_quiz():
    quiz = _quiz()
    worker = _Worker(
        _ready_settings(),
        {"choices": [{"questionId": "q01", "subject": "", "coreConcept": ""}]},
    )
    result = illustration_worker.enrich_quiz(worker, object(), quiz)
    assert result is quiz
    assert len(result["questions"]) == 4
    assert all("illustration" not in question for question in result["questions"])


def test_enrich_quiz_uses_configured_concurrency_cap(monkeypatch):
    settings = _ready_settings(question_illustration_concurrency=2)
    choices = [
        _choice(f"q{i:02}")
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
            **_choice(question["questionId"]),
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
                _choice("q01"),
                _choice("q02", "叶片气孔与蒸腾作用的关系"),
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
    prompts = []
    monkeypatch.setattr(
        illustration_worker,
        "_image_url_for_prompt",
        lambda _settings, prompt: prompts.append(prompt) or "https://image.example/result.png",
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
        illustration_worker._format_visual_brief(_choice("q01")),
        "question-illustrations/b3ee292e-f79f-4b68-a1ed-54136cc21a54/q01.png",
    )

    assert result["objectKey"].endswith("/q01.png")
    assert bucket.headers["x-oss-object-acl"] == "private"
    assert bucket.headers["Content-Type"] == "image/png"
    assert "媒介、色彩、写实程度和构图" in prompts[0]
    assert "学科：生物" in prompts[0]
    assert "水分沿植物体内的导管运输" in prompts[0]
    assert "不添加题目未说明的植物种类" in prompts[0]
    assert "不套用固定画风" in prompts[0]
    assert "不凭常见模板补出可辨认的具体细节" in prompts[0]
    assert "不按学科常见场景自行补充物体" in prompts[0]


@pytest.mark.parametrize(
    ("subject", "concept", "visual_form", "anchor", "exclusion"),
    [
        (
            "生物",
            "植物蒸腾",
            "自然观察插画，突出叶片和水汽运动",
            "水汽经叶片气孔散出",
            "不画题目未提及的植物品种",
        ),
        (
            "物理",
            "光的反射",
            "简洁光路图，准确呈现入射光与反射光关系",
            "光线经平面镜反射",
            "不增加题目未提及的光学器材",
        ),
        (
            "历史",
            "古代丝路贸易",
            "依据题目时代背景的克制历史场景插画",
            "商队通过陆路进行货物交换",
            "不虚构具体人物、服饰细节或地名",
        ),
        (
            "语文",
            "诗歌中的秋日意象",
            "淡彩文学插画，呈现题干明确提到的景物关系",
            "题干出现落叶与秋风意象",
            "不把象征意义画成题目没有说明的事实",
        ),
    ],
)
def test_generation_prompt_preserves_subject_specific_visual_direction(
    subject, concept, visual_form, anchor, exclusion
):
    visual_brief = illustration_worker._format_visual_brief(
        {
            "subject": subject,
            "coreConcept": concept,
            "visualForm": visual_form,
            "factualAnchors": [anchor],
            "exclusions": [exclusion],
        }
    )
    prompt = illustration_worker._build_generation_prompt(visual_brief)

    assert f"学科：{subject}" in prompt
    assert f"核心概念：{concept}" in prompt
    assert visual_form in prompt
    assert anchor in prompt
    assert exclusion in prompt
    assert "不套用固定画风" in prompt
    assert "不添加额外事实或结论" in prompt
    assert "不凭常见模板补出可辨认的具体细节" in prompt
    assert "不按学科常见场景自行补充物体" in prompt
    assert "不含文字、标签" in prompt


@pytest.mark.parametrize(
    ("model", "expected_negative_prompt"),
    [("qwen-image-3.0", True), ("qwen-image-3.0-plus", True), ("qwen-image-edit-v2", False)],
)
def test_image_provider_async_task_is_polled_and_gates_negative_prompt(
    monkeypatch, model, expected_negative_prompt
):
    settings = _ready_settings(
        question_illustration_model=model,
        question_illustration_timeout_seconds=10,
        question_illustration_poll_seconds=1,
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
    assert requests[0][1]["json"]["model"] == model
    assert requests[0][1]["json"]["input"]["messages"] == [
        {"role": "user", "content": [{"text": "教育插图"}]}
    ]
    parameters = requests[0][1]["json"]["parameters"]
    assert parameters["size"] == "1024*1024"
    assert parameters["n"] == 1
    assert ("negative_prompt" in parameters) is expected_negative_prompt
    if expected_negative_prompt:
        assert "塑料质感" in parameters["negative_prompt"]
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


def test_question_illustration_response_accepts_source_media_and_legacy_png():
    legacy = QuestionIllustrationView.model_validate(
        {"url": "https://private.example/png", "mimeType": "image/png", "width": 64}
    )
    source = QuestionIllustrationView.model_validate(
        {
            "url": "https://private.example/jpeg",
            "mimeType": "image/jpeg",
            "sourceText": "资料.pdf · 第2页",
        }
    )

    assert legacy.mimeType == "image/png" and legacy.sourceText is None
    assert source.mimeType == "image/jpeg" and source.sourceText == "资料.pdf · 第2页"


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
        "app.api.attempts.public_question_illustration",
        lambda _db, _settings, _user_id, _reference: {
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


def test_rag_source_receipt_snapshot_keeps_stable_reference_not_signed_url():
    reference = {
        "kind": "knowledge_document_image",
        "documentId": "document-id",
        "sourceReference": "figures/tide.png",
        "sourceTitle": "物理资料.pdf",
        "location": "第4页",
    }
    question = {
        "questionId": "q01",
        "type": "judge",
        "stem": "题目",
        "options": [],
        "correctOptionIds": ["A"],
        "explanation": "解释",
        "evidenceIds": ["e1"],
        "illustration": reference,
    }
    receipt = AnswerReceipt(
        question=QuestionView(
            questionId="q01",
            type="judge",
            stem="题目",
            options=[],
            index=0,
            aiGenerated=True,
            illustration={
                "url": "https://private.example/short-lived",
                "mimeType": "image/jpeg",
                "sourceText": "物理资料.pdf · 第4页",
            },
        ),
        selectedOptionIds=["A"],
        correctOptionIds=["A"],
        isCorrect=True,
        explanation="解释",
        evidence=[{"evidenceId": "e1", "sourceTitle": "物理资料.pdf", "text": "证据"}],
        answeredCount=1,
        totalQuestions=1,
    )

    stored = _receipt_snapshot(receipt, question)

    assert stored["question"]["illustrationRef"] == reference
    assert "url" not in stored["question"]["illustration"]
    assert stored["question"]["illustration"]["sourceText"] == "物理资料.pdf · 第4页"
    assert (
        _question_snapshot_from_receipt(stored)["illustration"] == reference
    )


def test_rag_source_image_projection_checks_document_owner_and_resigns(
    database, settings, monkeypatch
):
    from uuid import uuid4

    from sqlalchemy import select

    from app import db

    now = db.utcnow()
    with database.begin() as session:
        owner = db.User(app_id="test-wechat", openid=uuid4().hex)
        other = db.User(app_id="test-wechat", openid=uuid4().hex)
        session.add_all([owner, other])
        session.flush()
        document = db.KnowledgeDocument(
            user_id=owner.id,
            filename="物理资料.pdf",
            media_type="application/pdf",
            size_bytes=20,
            storage_key=f"knowledge-documents/{owner.id}/source.pdf",
            status="READY",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        image = db.KnowledgeDocumentImage(
            document_id=document.id,
            user_id=owner.id,
            source_reference="figures/tide.png",
            original_filename="tide.png",
            object_key=f"knowledge-document-images/{owner.id}/{document.id}/{'a' * 32}.png",
            media_type="image/jpeg",
            size_bytes=30,
            created_at=now,
        )
        session.add(image)
        session.flush()
        owner_id, other_id, document_id = owner.id, other.id, document.id

    reference = {
        "kind": "knowledge_document_image",
        "documentId": document_id,
        "sourceReference": "figures/tide.png",
        "sourceTitle": "物理资料.pdf",
        "location": "第4页",
    }
    with database.begin() as session:
        session.add(
            db.MistakeItem(
                user_id=owner_id,
                fingerprint="b" * 64,
                question_snapshot={"illustration": reference},
                latest_receipt={"question": {"illustrationRef": reference}},
                topic_key="topic-1",
                topic_title="潮汐",
                wrong_count=1,
                first_wrong_at=now,
                last_wrong_at=now,
                status=db.MistakeStatus.TO_REVIEW.value,
                created_at=now,
                updated_at=now,
            )
        )

    signed = []
    monkeypatch.setattr(
        illustration_service,
        "sign_document_image",
        lambda _settings, **kwargs: signed.append(kwargs)
        or f"https://private.example/source/{len(signed)}",
    )
    with database() as session:
        projected = illustration_service.public_question_illustration(
            session, settings, owner_id, reference
        )
        assert projected == {
            "url": "https://private.example/source/1",
            "mimeType": "image/jpeg",
            "width": None,
            "height": None,
            "sourceText": "物理资料.pdf · 第4页",
        }
        refreshed = illustration_service.public_question_illustration(
            session, settings, owner_id, reference
        )
        assert refreshed["url"] == "https://private.example/source/2"
        assert illustration_service.public_question_illustration(
            session, settings, other_id, reference
        ) is None
        assert illustration_service.public_question_illustration(
            session,
            settings,
            owner_id,
            {**reference, "sourceReference": "deleted.png"},
        ) is None
        mistake = session.scalar(
            select(db.MistakeItem).where(db.MistakeItem.fingerprint == "b" * 64)
        )
        from app.api.mistakes import _view as mistake_view

        projected_mistake = mistake_view(mistake, settings, session)
        assert projected_mistake.question["illustration"]["sourceText"] == "物理资料.pdf · 第4页"
        assert projected_mistake.latestReceipt["question"]["illustration"]["url"].endswith("/3")
        without_location = illustration_service.public_question_illustration(
            session, settings, owner_id, {**reference, "location": None}
        )
        assert without_location["sourceText"] == "物理资料.pdf"
    assert len(signed) == 4
    assert signed[0]["user_id"] == owner_id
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
