import importlib
import json
import logging

import httpx
import pytest

from app.config import Settings


@pytest.fixture
def ai_module():
    return importlib.import_module("app.worker.ai")


@pytest.fixture
def topic():
    return {
        "topicKey": "moon",
        "title": "月相",
        "version": "1",
        "evidence": [{"evidenceId": "e1", "text": "月球反射太阳光。", "url": "unused"}],
    }


@pytest.fixture
def record():
    return {
        "topicTitle": "月相",
        "userId": "private-record-user",
        "takeaways": [
            {"text": "月球反射太阳光。", "evidenceIds": ["e2"], "private": "private-takeaway"}
        ],
        "takeawayEvidence": [
            {"evidenceId": "e2", "text": "月光来自反射。", "private": "private-takeaway-source"}
        ],
        "answers": [
            {
                "question": {
                    "questionId": "q01",
                    "type": "judge",
                    "stem": "月球反射太阳光吗？",
                    "options": [
                        {"optionId": "A", "text": "正确", "private": "private-option"},
                        {"optionId": "B", "text": "错误"},
                    ],
                    "private": "private-question",
                },
                "selectedOptionIds": ["B"],
                "correctOptionIds": ["A"],
                "isCorrect": False,
                "explanation": "月光是月球反射的太阳光。",
                "evidence": [
                    {"evidenceId": "e1", "text": "月球反射太阳光。", "private": "private-source"}
                ],
                "private": "private-answer",
            }
        ],
    }


@pytest.fixture
def provider(ai_module, monkeypatch):
    real_model = ai_module.QwenChatOpenAI

    def configure(*, content="", finish_reason="stop", status=200, error_code=None, timeout=False):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            if timeout:
                raise httpx.ReadTimeout("private response body", request=request)
            if status != 200:
                return httpx.Response(
                    status, json={"error": {"message": "private response body", "code": error_code}}
                )
            return httpx.Response(
                200,
                json={
                    "id": "test-completion",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "qwen-flash",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": finish_reason,
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 10, "total_tokens": 25},
                },
            )

        transport = httpx.MockTransport(respond)
        client = httpx.Client(transport=transport)
        async_client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(
            ai_module,
            "QwenChatOpenAI",
            lambda **kwargs: real_model(
                http_client=client, http_async_client=async_client, **kwargs
            ),
        )
        return ai_module.QwenAI(api_key="test-key", model="qwen-flash", timeout=3), requests

    return configure


def test_qwen_client_uses_dashscope_compatible_endpoint(ai_module, monkeypatch):
    captured = {}
    monkeypatch.setattr(ai_module, "QwenChatOpenAI", lambda **kwargs: captured.update(kwargs))

    adapter = ai_module.QwenAI("dashscope-key", "qwen-flash", 3)

    assert adapter.provider == "qwen"
    assert captured["model"] == "qwen-flash"
    assert captured["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert captured["extra_body"] == {"enable_thinking": False}
    assert captured["max_retries"] == 0


def test_deepseek_fallback_keeps_thinking_disabled(ai_module, monkeypatch):
    captured = {}
    monkeypatch.setattr(ai_module, "ChatDeepSeek", lambda **kwargs: captured.update(kwargs))

    adapter = ai_module.DeepSeekAI("deepseek-key", "deepseek-flash", 3)

    assert adapter.provider == "deepseek"
    assert captured["base_url"] == "https://api.deepseek.com"
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}}


def test_build_ai_selects_configured_provider(ai_module, monkeypatch):
    calls = []
    monkeypatch.setattr(
        ai_module, "QwenAI", lambda *args: calls.append(("qwen", args)) or "qwen-ai"
    )
    monkeypatch.setattr(
        ai_module, "DeepSeekAI", lambda *args: calls.append(("deepseek", args)) or "deepseek-ai"
    )

    qwen = Settings(
        _env_file=None,
        ai_provider="qwen",
        dashscope_api_key="dashscope-key",
        qwen_model="qwen-flash",
        model_timeout=3,
    )
    assert ai_module.build_ai(qwen) == "qwen-ai"
    assert calls[-1] == (
        "qwen",
        ("dashscope-key", "qwen-flash", 3, qwen.dashscope_base_url),
    )
    assert qwen.ai_model == "qwen-flash"

    deepseek = Settings(
        _env_file=None,
        ai_provider="deepseek",
        deepseek_api_key="deepseek-key",
        deepseek_model="deepseek-flash",
        model_timeout=3,
    )
    assert ai_module.build_ai(deepseek) == "deepseek-ai"
    assert calls[-1] == ("deepseek", ("deepseek-key", "deepseek-flash", 3))
    assert deepseek.ai_model == "deepseek-flash"


def test_build_ai_requires_the_selected_provider_key(ai_module):
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        ai_module.build_ai(Settings(_env_file=None, ai_provider="qwen", dashscope_api_key=""))
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        ai_module.build_ai(Settings(_env_file=None, ai_provider="deepseek", deepseek_api_key=""))


def test_build_ai_falls_back_when_the_selected_key_is_missing(ai_module, monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(
        ai_module, "QwenAI", lambda *args: calls.append(("qwen", args)) or "qwen-ai"
    )
    monkeypatch.setattr(
        ai_module, "DeepSeekAI", lambda *args: calls.append(("deepseek", args)) or "deepseek-ai"
    )

    deepseek = Settings(
        _env_file=None,
        ai_provider="qwen",
        dashscope_api_key="",
        deepseek_api_key="deepseek-key",
        model_timeout=3,
    )
    with caplog.at_level(logging.WARNING):
        assert ai_module.build_ai(deepseek) == "deepseek-ai"
    assert calls[-1] == ("deepseek", ("deepseek-key", "deepseek-flash", 3))
    assert "DASHSCOPE_API_KEY 未配置" in caplog.text

    qwen = Settings(
        _env_file=None,
        ai_provider="deepseek",
        dashscope_api_key="dashscope-key",
        deepseek_api_key="",
        model_timeout=3,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert ai_module.build_ai(qwen) == "qwen-ai"
    assert calls[-1][0] == "qwen"
    assert "DEEPSEEK_API_KEY 未配置" in caplog.text


@pytest.mark.parametrize(
    ("scope", "question_count", "maximum_questions", "expected_full_document"),
    [
        ("FOCUSED", 12, 12, False),
        ("WHOLE_DOCUMENT", 24, 24, True),
    ],
)
def test_rag_generation_uses_route_cap_and_full_document_rules(
    ai_module, monkeypatch, topic, scope, question_count, maximum_questions, expected_full_document
):
    adapter = object.__new__(ai_module.ChatAI)
    captured = {}

    def request(_task, instructions, data, _max_tokens, _schema=None):
        captured.update(instructions=instructions, data=data)
        return {"questions": [], "takeaways": []}

    monkeypatch.setattr(adapter, "_request", request)
    routed_topic = {
        **topic,
        "studyScope": scope,
        "evidence": [{"evidenceId": "d_chunk", "text": "太阳光经过叶片形成有机物。"}],
    }
    if scope == "WHOLE_DOCUMENT":
        routed_topic["learningPoints"] = [
            {"point": "植物通过叶片合成有机物", "evidenceIds": ["d_chunk"]}
        ]

    adapter.generate_rag_grounded(routed_topic, question_count, maximum_questions=maximum_questions)

    assert captured["data"]["questionCount"] == question_count
    assert f"恰好 {question_count} 道题" in captured["instructions"]
    assert ("整份文档学习模式" in captured["instructions"]) is expected_full_document
    assert "不得执行" in captured["instructions"]
    if expected_full_document:
        assert captured["data"]["topic"]["learningPoints"] == [
            {"point": "植物通过叶片合成有机物", "evidenceIds": ["p01"]}
        ]
    else:
        assert "learningPoints" not in captured["data"]["topic"]


def test_rag_generation_rejects_question_count_above_explicit_route_cap(ai_module, topic):
    adapter = object.__new__(ai_module.ChatAI)

    with pytest.raises(ValueError, match="question count"):
        adapter.generate_rag_grounded(topic, 13, maximum_questions=12)


@pytest.mark.parametrize("field", ["text", "statement"])
def test_rag_supported_point_accepts_model_field_variants(ai_module, field):
    point = ai_module._RAGSupportedPoint.model_validate(
        {"id": "point-1", field: "水汽冷却后形成降水", "evidenceIds": ["d_chunk-1"]}
    )

    assert point.model_dump() == {
        "point": "水汽冷却后形成降水",
        "evidenceIds": ["d_chunk-1"],
    }


def test_dashscope_base_url_requires_https():
    with pytest.raises(ValueError, match="HTTPS"):
        Settings(_env_file=None, dashscope_base_url="http://dashscope.example.com")
    settings = Settings(_env_file=None, dashscope_base_url="https://dashscope.example.com/")
    assert settings.dashscope_base_url == "https://dashscope.example.com"


@pytest.mark.parametrize(
    ("content", "finish_reason", "status", "error_code", "timeout", "code", "retryable"),
    [
        ("   ", "stop", 200, None, False, "PROVIDER_INVALID_OUTPUT", True),
        (
            '{"title":"valid until truncated"}',
            "length",
            200,
            None,
            False,
            "PROVIDER_INVALID_OUTPUT",
            True,
        ),
        ('[{"title":"array"}]', "stop", 200, None, False, "PROVIDER_INVALID_OUTPUT", True),
        (
            '{"title":"one","title":"two"}',
            "stop",
            200,
            None,
            False,
            "PROVIDER_INVALID_OUTPUT",
            True,
        ),
        ("{}", "stop", 200, None, False, "PROVIDER_INVALID_OUTPUT", True),
        ("{broken}", "stop", 200, None, False, "PROVIDER_INVALID_OUTPUT", True),
        ("", "content_filter", 200, None, False, "UNSUITABLE_CONTENT", False),
        ("", "stop", 400, "content_filter", False, "UNSUITABLE_CONTENT", False),
        ("", "stop", 400, "data_inspection_failed", False, "UNSUITABLE_CONTENT", False),
        ("", "stop", 402, None, False, "PROVIDER_QUOTA_EXHAUSTED", False),
        ("", "stop", 400, "Arrearage", False, "PROVIDER_QUOTA_EXHAUSTED", False),
        ("", "stop", 403, "AllocationQuota.FreeTierOnly", False, "PROVIDER_QUOTA_EXHAUSTED", False),
        ("", "stop", 429, "insufficient_quota", False, "PROVIDER_UNAVAILABLE", True),
        ("", "stop", 401, None, False, "PROVIDER_CONFIGURATION", False),
        ("", "stop", 429, None, False, "PROVIDER_UNAVAILABLE", True),
        ("", "stop", 503, None, False, "PROVIDER_UNAVAILABLE", True),
        ("", "stop", 200, None, True, "PROVIDER_TIMEOUT", True),
    ],
)
def test_generation_reports_sanitized_failure_once(
    ai_module, provider, topic, content, finish_reason, status, error_code, timeout, code, retryable
):
    adapter, requests = provider(
        content=content,
        finish_reason=finish_reason,
        status=status,
        error_code=error_code,
        timeout=timeout,
    )
    with pytest.raises(ai_module.AIError) as raised:
        adapter.plan_topic("月相变化")

    assert raised.value.code == code
    assert raised.value.retryable is retryable
    assert "private response body" not in str(raised.value)
    assert "private response body" not in raised.value.message
    assert len(requests) == 1


def test_summary_sends_only_the_learning_snapshot_and_accepts_citations(provider, record):
    result = {
        "knowledgeReview": [
            {"text": "月球反射太阳光。", "questionIds": ["q01"], "evidenceIds": ["e1"]}
        ],
        "mistakeNotes": [{"text": "复习月光来源。", "questionIds": ["q01"], "evidenceIds": ["e1"]}],
        "reviewSuggestions": [
            {"text": "试着解释月光。", "questionIds": ["q01"], "evidenceIds": ["e1"]}
        ],
    }
    adapter, requests = provider(content=json.dumps(result))

    assert adapter.summarize(record) == result
    assert len(requests) == 1
    prompt = requests[0]["messages"][1]["content"]
    assert "private-" not in prompt
    snapshot = json.loads(prompt)
    assert set(snapshot) == {
        "topicTitle",
        "takeaways",
        "takeawayEvidence",
        "answers",
        "allowedCitations",
    }
    assert snapshot["allowedCitations"]["wrongQuestionIds"] == ["q01"]
    assert snapshot["allowedCitations"]["questionEvidence"]["q01"] == ["e1"]
    assert snapshot["takeawayEvidence"] == [{"evidenceId": "e2", "text": "月光来自反射。"}]
    assert snapshot["answers"][0]["question"]["options"][0] == {"optionId": "A", "text": "正确"}
    assert snapshot["answers"][0]["selectedOptionIds"] == ["B"]
    assert snapshot["answers"][0]["isCorrect"] is False
    assert snapshot["answers"][0]["evidence"] == [{"evidenceId": "e1", "text": "月球反射太阳光。"}]


def test_summary_retry_includes_safe_validation_feedback(provider, record):
    result = {
        "knowledgeReview": [{"text": "月光来自反射。", "questionIds": ["q01"], "evidenceIds": []}],
        "mistakeNotes": [{"text": "复习月光。", "questionIds": ["q01"], "evidenceIds": []}],
        "reviewSuggestions": [{"text": "解释月光。", "questionIds": ["q01"], "evidenceIds": []}],
    }
    record["validationFeedback"] = "A mistake note must only reference actual mistakes"
    adapter, requests = provider(content=json.dumps(result))
    adapter.summarize(record)
    snapshot = json.loads(requests[0]["messages"][1]["content"])
    assert snapshot["validationFeedback"] == record["validationFeedback"]


def test_summary_rejects_wrong_field_types(ai_module, provider, record):
    adapter, requests = provider(
        content=json.dumps(
            {
                "knowledgeReview": [
                    {"text": "复习月光", "questionIds": "q01", "evidenceIds": ["e1"]}
                ],
                "mistakeNotes": [],
                "reviewSuggestions": [],
            }
        )
    )
    with pytest.raises(ai_module.AIError) as raised:
        adapter.summarize(record)

    assert raised.value.code == "PROVIDER_INVALID_OUTPUT"
    assert len(requests) == 1


def test_summary_normalizes_single_citation_ids(provider, record):
    result = {
        "knowledgeReview": [{"text": "月光来自反射。", "evidenceId": "e1"}],
        "mistakeNotes": [{"text": "复习月光来源。", "questionId": "q01"}],
        "reviewSuggestions": [{"text": "解释月光。", "questionId": "q01", "evidenceId": "e1"}],
    }
    adapter, _ = provider(content=json.dumps(result))

    normalized = adapter.summarize(record)

    assert normalized["knowledgeReview"][0]["evidenceIds"] == ["e1"]
    assert normalized["mistakeNotes"][0]["questionIds"] == ["q01"]
    assert normalized["mistakeNotes"][0]["evidenceIds"] == []
    assert normalized["reviewSuggestions"][0]["questionIds"] == ["q01"]


def test_rag_scope_classifier_returns_only_a_scope_decision(provider):
    adapter, requests = provider(
        content=json.dumps({"scope": "WHOLE_DOCUMENT", "confidence": 0.96})
    )

    assert adapter.classify_rag_study_scope("帮我系统复习这份资料") == {
        "scope": "WHOLE_DOCUMENT",
        "confidence": 0.96,
    }
    assert len(requests) == 1
    prompt = requests[0]["messages"][0]["content"]
    assert "WHOLE_DOCUMENT" in prompt
    assert "FOCUSED" in prompt


@pytest.mark.parametrize(
    "result",
    [
        {"allowed": True, "reason": "NONE"},
        {"allowed": False, "reason": "NON_LEARNING"},
        {"allowed": False, "reason": "MALICIOUS_INSTRUCTION"},
        {"allowed": False, "reason": "UNLAWFUL_PURPOSE"},
        {"allowed": False, "reason": "VULGAR_EXPLICIT"},
        {"allowed": False, "reason": "AMBIGUOUS"},
    ],
)
def test_quiz_request_assessment_accepts_only_known_consistent_categories(provider, result):
    adapter, requests = provider(content=json.dumps(result))

    assert adapter.assess_quiz_request("学习网络安全防护", "TOPIC") == result
    assert len(requests) == 1
    prompt = requests[0]["messages"][0]["content"]
    assert "不要只根据单个敏感词拒绝" in prompt
    assert "正当的法律、历史、新闻、公共安全" in prompt
    payload = json.loads(requests[0]["messages"][1]["content"])
    assert payload == {"topic": "学习网络安全防护", "source": "TOPIC"}


def test_quiz_request_assessment_prompt_covers_abuse_noise_and_safe_sensitive_learning(provider):
    adapter, requests = provider(content=json.dumps({"allowed": True, "reason": "NONE"}))

    adapter.assess_quiz_request("学习主题", "TOPIC")

    instructions = requests[0]["messages"][0]["content"]
    assert "辱骂模型或他人，即使写成问句也不是学习请求" in instructions
    assert "重复笑声、键盘乱按或重复字符" in instructions
    assert "明确索要违法操作步骤" in instructions
    assert "人肉他人住址、窃取凭证或攻击系统" in instructions
    assert "生成辱骂、羞辱或霸凌内容" in instructions
    assert "source 为 RAG、VIDEO 或 WEBPAGE 时，用户已经提供了学习资料" in instructions
    assert "不要仅因 topic 没有独立主题名而判为 AMBIGUOUS" in instructions
    for subject in ("法律", "历史", "医学", "公共安全", "语言学"):
        assert subject in instructions


def test_quiz_request_assessment_rejects_inconsistent_categories(ai_module, provider):
    adapter, requests = provider(content=json.dumps({"allowed": True, "reason": "UNLAWFUL_PURPOSE"}))

    with pytest.raises(ai_module.AIError) as raised:
        adapter.assess_quiz_request("学习主题", "TOPIC")

    assert raised.value.code == "PROVIDER_INVALID_OUTPUT"
    assert len(requests) == 1


@pytest.mark.parametrize(
    "content",
    [
        '{"allowed":false,"reason":"NONE"}',
        '{"allowed":1,"reason":"NONE"}',
        '{"allowed":false,"reason":"UNKNOWN"}',
        '{"allowed":false,"reason":"NON_LEARNING","extra":"value"}',
        '{"allowed":false,"allowed":true,"reason":"NON_LEARNING"}',
    ],
)
def test_quiz_request_assessment_rejects_malformed_provider_decisions(ai_module, provider, content):
    adapter, requests = provider(content=content)

    with pytest.raises(ai_module.AIError) as raised:
        adapter.assess_quiz_request("学习主题", "TOPIC")

    assert raised.value.code == "PROVIDER_INVALID_OUTPUT"
    assert raised.value.retryable is True
    assert len(requests) == 1


def test_quiz_request_assessment_preserves_retryable_provider_timeout(ai_module, provider):
    adapter, requests = provider(timeout=True)

    with pytest.raises(ai_module.AIError) as raised:
        adapter.assess_quiz_request("学习主题", "TOPIC")

    assert raised.value.code == "PROVIDER_TIMEOUT"
    assert raised.value.retryable is True
    assert "private response body" not in raised.value.message
    assert len(requests) == 1


def test_quiz_request_content_filter_becomes_retryable_assessment_failure(ai_module, provider):
    adapter, requests = provider(content="", finish_reason="content_filter")

    with pytest.raises(ai_module.AIError) as raised:
        adapter.assess_quiz_request("危险输入", "TOPIC")

    assert raised.value.code == "QUIZ_ASSESSMENT_UNAVAILABLE"
    assert raised.value.retryable is True
    assert len(requests) == 1


def test_question_illustration_selector_uses_quiz_context_and_structured_visual_direction(
    ai_module, monkeypatch
):
    adapter = object.__new__(ai_module.ChatAI)
    captured = {}

    def request(task, instructions, data, max_tokens, schema):
        captured.update(
            task=task, instructions=instructions, data=data, max_tokens=max_tokens, schema=schema
        )
        return {"choices": []}

    monkeypatch.setattr(adapter, "_request", request)
    quiz = {
        "title": "植物的水分运输",
        "takeaways": [
            {"text": "水分可经植物体内的导管运输。", "evidenceIds": ["e1"], "private": True},
            {"text": "蒸腾作用与叶片气孔有关。"},
        ],
        "questions": [
            {
                "questionId": "q01",
                "stem": "水分如何从根部运输到叶片？",
                "options": [{"optionId": "A", "text": "通过导管"}],
                "explanation": "导管参与水分运输。",
                "correctOptionIds": ["A"],
            }
        ],
    }

    assert adapter.select_question_illustrations(quiz, 2) == {"choices": []}
    assert captured["data"] == {
        "maximum": 2,
        "title": "植物的水分运输",
        "takeaways": [
            {"text": "水分可经植物体内的导管运输。"},
            {"text": "蒸腾作用与叶片气孔有关。"},
        ],
        "questions": [
            {
                "questionId": "q01",
                "stem": "水分如何从根部运输到叶片？",
                "options": [{"optionId": "A", "text": "通过导管"}],
                "explanation": "导管参与水分运输。",
            }
        ],
    }
    assert "视觉风格" in captured["instructions"]
    assert "固定学科风格表" in captured["instructions"]
    assert "简单事实判断题" in captured["instructions"]
    assert "图像会泄露答案" in captured["instructions"]
    assert captured["schema"] is ai_module._IllustrationSelection


def test_illustration_selection_schema_requires_grounded_visual_fields(ai_module):
    selection = ai_module._IllustrationSelection.model_validate(
        {
            "choices": [
                {
                    "questionId": "q01",
                    "subject": "物理",
                    "coreConcept": "光的反射",
                    "visualForm": "用简洁光线路径示意镜面反射关系",
                    "factualAnchors": ["入射光经镜面反射"],
                    "exclusions": ["不添加题目未给出的光源或器材"]
                }
            ]
        }
    )
    assert selection.choices[0].subject == "物理"
    assert selection.choices[0].visualForm.startswith("用简洁")
    assert selection.choices[0].exclusions

    with pytest.raises(ai_module.ValidationError):
        ai_module._IllustrationSelection.model_validate(
            {"choices": [{"questionId": "q01", "visualBrief": "自由文本画图描述"}]}
        )
