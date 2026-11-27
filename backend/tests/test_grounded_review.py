from copy import deepcopy

import pytest

from app.worker.quality import GroundedReview, evaluate_review, review_input


@pytest.fixture
def case():
    source = {"evidenceId": "ref", "text": "独立测试确认了甲和乙，排除了丙、丁。"}
    topic = {
        "topicKey": "case",
        "title": "测试主题",
        "scope": "适用条件",
        "version": "1",
        "evidence": [source],
    }
    question = {
        "questionId": "q01",
        "type": "multi",
        "stem": "哪些条件成立？",
        "options": [{"optionId": key, "text": value} for key, value in zip("ABCD", "甲乙丙丁")],
        "correctOptionIds": ["A", "B"],
        "explanation": "旧答案指向 E 和 web-123。",
        "evidenceIds": ["ref"],
    }
    quiz = {
        "title": "测试主题",
        "questions": [question],
        "takeaways": [{"text": "甲和乙成立。", "evidenceIds": ["ref"]}],
    }
    citation = {"evidenceId": "ref", "quote": source["text"]}
    verdict = {
        "questions": [
            {
                "questionId": "q01",
                "learningValue": True,
                "unambiguous": True,
                "options": [
                    {
                        "optionId": key,
                        "status": status,
                        "reason": "资料给出了相应条件。",
                        "citations": [citation],
                    }
                    for key, status in zip(
                        "ABCD", ["supported", "supported", "excluded", "excluded"]
                    )
                ],
            }
        ],
        "takeaways": [{"index": 0, "citations": [citation]}],
    }
    return topic, quiz, verdict


def test_blind_review_and_final_explanation_use_current_options(case):
    topic, quiz, verdict = case
    request = review_input(topic, quiz)
    assert "correctOptionIds" not in str(request)
    assert "旧答案" not in str(request)
    assert "evidenceIds" not in request["questions"][0]
    quiz["questions"][0]["options"].reverse()
    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))
    assert result.issues == []
    assert result.quiz["questions"][0]["explanation"].startswith("A 不符合")
    assert result.quiz["questions"][0]["evidenceIds"] == ["ref"]
    assert "web-123" not in result.quiz["questions"][0]["explanation"]


def test_review_accepts_multiple_verified_excerpts_from_the_same_source(case):
    topic, quiz, verdict = case
    phrases = ["独立测试确认了甲", "确认了甲和乙", "甲和乙，排除了丙、丁"]
    citations = [{"evidenceId": "ref", "quote": phrase} for phrase in phrases]
    verdict["questions"][0]["options"][0]["citations"] = citations

    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))

    assert result.issues == []
    assert result.quiz["questions"][0]["evidenceIds"] == ["ref"]


@pytest.mark.parametrize("coverage_issue", [False, True, "缺少适用条件"])
def test_review_respects_set_coverage_flag(case, coverage_issue):
    topic, quiz, verdict = case
    verdict["coverageIssue"] = coverage_issue

    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))

    assert (result.quiz is None) == bool(coverage_issue)


@pytest.mark.parametrize(
    "defect",
    [
        "wrong_key",
        "unknown",
        "all_true",
        "bad_quote",
        "low_value",
        "duplicate",
        "missing",
        "bad_takeaway",
    ],
)
def test_grounded_review_rejects_defects(case, defect):
    topic, quiz, verdict = deepcopy(case)
    row = verdict["questions"][0]
    if defect == "wrong_key":
        quiz["questions"][0]["correctOptionIds"] = ["A", "C"]
    elif defect == "unknown":
        row["options"][2].update(status="unknown", searchQuery="测试 适用条件 丙")
    elif defect == "all_true":
        for option in row["options"]:
            option["status"] = "supported"
    elif defect == "bad_quote":
        row["options"][0]["citations"] = [{"evidenceId": "ref", "quote": "资料中不存在的原话"}]
    elif defect == "low_value":
        row["learningValue"] = False
    elif defect == "duplicate":
        row["options"].append(row["options"][0])
    elif defect == "missing":
        row["options"].pop()
    elif defect == "bad_takeaway":
        verdict["takeaways"][0]["citations"] = []
    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))
    assert result.quiz is None and result.issues
    assert result.queries == (["测试 适用条件 丙"] if defect == "unknown" else [])


@pytest.mark.parametrize("provider", ["QwenAI", "DeepSeekAI"])
@pytest.mark.parametrize("finish_reason", ["stop", "length", "invalid_schema"])
def test_adapters_send_blind_payload_and_reject_invalid_output(case, provider, finish_reason):
    import json

    from langchain_core.messages import AIMessage

    from app.worker import ai

    topic, quiz, verdict = case
    adapter = getattr(ai, provider)("fixture-key", "fixture-model", 1)

    def invoke(messages, max_tokens):
        payload = json.loads(messages[-1].content)
        assert set(payload) == {"topic", "questions", "takeaways"}
        assert "correctOptionIds" not in str(payload)
        assert "旧答案" not in str(payload)
        assert max_tokens >= 6000
        return AIMessage(
            content=json.dumps(verdict if finish_reason != "invalid_schema" else {"wrong": 1}),
            response_metadata={"finish_reason": "length" if finish_reason == "length" else "stop"},
        )

    adapter._invoke = invoke
    if finish_reason == "stop":
        assert adapter.review_grounded(topic, quiz) == GroundedReview.model_validate(verdict)
    else:
        with pytest.raises(ai.AIError) as raised:
            adapter.review_grounded(topic, quiz)
        assert raised.value.code == "PROVIDER_INVALID_OUTPUT"


def test_targeted_grounded_repair_rejects_an_incomplete_patch_without_fallback(case):
    import json

    from langchain_core.messages import AIMessage

    from app.worker.ai import AIError, QwenAI

    topic, quiz, _ = case
    adapter = QwenAI("fixture-key", "fixture-model", 1)
    calls = []

    def invoke(messages, _max_tokens):
        calls.append(json.loads(messages[-1].content))
        assert calls[-1]["topic"]["evidence"][0]["evidenceId"] == "p01"
        return AIMessage(
            content='{"questions":[],"takeaways":null}',
            response_metadata={"finish_reason": "stop"},
        )

    adapter._invoke = invoke
    with pytest.raises(AIError):
        adapter.repair_grounded(topic, quiz, ["q01 换成值得掌握的考点"])
    assert len(calls) == 1 and calls[0]["targetQuestionIds"] == ["q01"]


def test_grounded_repair_binds_only_replacement_citations():
    import json

    from langchain_core.messages import AIMessage

    from app.worker.ai import QwenAI
    from scripts.quiz_quality_eval import TOPICS, read_json, strict_reference_quiz

    topic = read_json(TOPICS / "seasons.v1.json")
    quiz = strict_reference_quiz()
    for index, question in enumerate(quiz["questions"], 1):
        question["questionId"] = f"q{index:02d}"
    source_id = topic["evidence"][0]["evidenceId"]
    replacement = {**quiz["questions"][0], "evidenceIds": ["p01"]}
    adapter = QwenAI("fixture-key", "fixture-model", 1)

    def invoke(_messages, _max_tokens):
        return AIMessage(
            content=json.dumps({"questions": [replacement], "takeaways": None}),
            response_metadata={"finish_reason": "stop"},
        )

    adapter._invoke = invoke
    result = adapter.repair_grounded(topic, quiz, ["q01 缺少可核实的依据"])
    assert result["questions"][0]["evidenceIds"] == [source_id]
    assert result["questions"][1:] == quiz["questions"][1:]
    assert result["takeaways"] == quiz["takeaways"]


@pytest.mark.parametrize("extra_reference", [None, "ref", "p99"])
def test_grounded_generation_binds_drafts_to_numbered_passages(case, extra_reference):
    import json

    from langchain_core.messages import AIMessage

    from app.worker.ai import QwenAI

    topic, _, _ = case
    adapter = QwenAI("fixture-key", "fixture-model", 1)

    def invoke(messages, _max_tokens):
        prompt = messages[0].content
        assert "值得掌握" in prompt and "模糊的主观分类" in prompt
        evidence = json.loads(messages[-1].content)["topic"]["evidence"]
        assert evidence == [{"evidenceId": "p01", "text": topic["evidence"][0]["text"]}]
        question_refs = ["p01", extra_reference] if extra_reference else ["p01"]
        return AIMessage(
            content=json.dumps(
                {
                    "questions": [{"questionId": "q01", "evidenceIds": question_refs}],
                    "takeaways": [{"text": "甲成立", "evidenceIds": ["p01"]}],
                }
            ),
            response_metadata={"finish_reason": "stop"},
        )

    adapter._invoke = invoke
    result = adapter.generate_grounded(topic)
    assert result["questions"][0]["evidenceIds"] == ([] if extra_reference else ["ref"])
    assert result["takeaways"][0]["evidenceIds"] == ["ref"]
    assert topic["evidence"][0]["evidenceId"] == "ref"


def known_cases():
    import json
    from pathlib import Path

    root = Path(__file__).parent / "fixtures" / "quiz_quality"
    return [
        case
        for name in ("acceptance.json", "wusong-regressions.json")
        for case in json.loads((root / name).read_text())
    ]


@pytest.mark.parametrize("item", known_cases(), ids=lambda item: item["id"])
def test_publication_gate_on_cross_topic_regressions(item):
    topic = item["topic"]
    quiz = {"title": topic["title"], "questions": [item["question"]], "takeaways": []}
    verdict = GroundedReview.model_validate({"questions": [item["judgments"]], "takeaways": []})
    result = evaluate_review(topic, quiz, verdict)
    if item["id"] == "literature-explanation-mismatch":
        assert result.quiz["questions"][0]["explanation"] != item["question"]["explanation"]
    else:
        assert (result.quiz is not None) == item["expected"]["publish"]
    if item["id"] == "wusong-q09-answer-omission":
        assert any("拟定答案不一致" in issue for issue in result.issues)
        assert any("依据不足" in issue for issue in result.issues)


def test_grounded_citations_can_use_server_assigned_exact_excerpt_ids(case):
    topic, quiz, verdict = case
    sent = review_input(topic, quiz)["topic"]["evidence"][0]
    assert sent["excerpts"][0] == {"excerptId": "s1", "text": topic["evidence"][0]["text"]}
    for row in (*verdict["questions"][0]["options"], verdict["takeaways"][0]):
        row["citations"] = [{"evidenceId": "ref", "excerptId": "s1"}]
    assert evaluate_review(topic, quiz, GroundedReview.model_validate(verdict)).issues == []
    verdict["questions"][0]["options"][0]["citations"][0]["excerptId"] = "s999"
    assert evaluate_review(topic, quiz, GroundedReview.model_validate(verdict)).quiz is None


def test_binary_judgment_reuses_evidence_for_logical_complement(case):
    topic, quiz, verdict = case
    question = quiz["questions"][0]
    question.update(
        type="judge",
        options=[{"optionId": "A", "text": "正确"}, {"optionId": "B", "text": "错误"}],
        correctOptionIds=["A"],
    )
    options = verdict["questions"][0]["options"][:2]
    options[1].update(status="excluded", citations=[])
    verdict["questions"][0]["options"] = options
    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))
    assert not result.issues and result.quiz["questions"][0]["evidenceIds"] == ["ref"]
    options[1]["status"] = "unknown"
    assert evaluate_review(topic, quiz, GroundedReview.model_validate(verdict)).issues


def test_review_keeps_eleven_passed_questions_when_one_question_fails(case):
    topic, quiz, verdict = deepcopy(case)
    template_question = quiz["questions"][0]
    template_review = verdict["questions"][0]
    quiz["questions"] = []
    verdict["questions"] = []
    for index in range(12):
        question_id = f"q{index + 1:02d}"
        quiz["questions"].append({**deepcopy(template_question), "questionId": question_id})
        row = {**deepcopy(template_review), "questionId": question_id}
        if index == 11:
            row["options"][2].update(
                status="unknown",
                reason="现有材料不足以判断该选项。",
                citations=[],
                searchQuery="主题 丙 条件",
            )
        verdict["questions"].append(row)

    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))

    assert result.quiz is None
    assert len(result.passed_questions) == 11
    assert [item["questionId"] for item in result.passed_questions] == [
        f"q{index:02d}" for index in range(1, 12)
    ]
    assert result.findings == [
        {
            "questionId": "q12",
            "stem": "哪些条件成立？",
            "optionId": "C",
            "optionText": "丙",
            "issueCode": "unknown_option",
            "reason": "现有材料不足以判断该选项。",
            "evidenceIds": [],
        }
    ]


def test_unknown_option_rechecked_against_new_evidence_records_contradiction(case):
    topic, quiz, verdict = deepcopy(case)
    verdict["questions"][0]["options"][2].update(
        status="unknown",
        reason="现有材料不足以判断该选项。",
        citations=[],
        searchQuery="主题 丙 条件",
    )
    first = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))
    assert first.findings[0]["issueCode"] == "unknown_option"

    topic["evidence"][0]["text"] = "独立测试确认了甲和乙，也确认丙符合条件，排除了丁。"
    verdict["questions"][0]["options"][2].update(
        status="supported",
        reason="新增材料明确说明丙符合条件。",
        citations=[{"evidenceId": "ref", "quote": "丙符合条件"}],
        searchQuery=None,
    )
    second = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))
    assert any(
        item["issueCode"] == "answer_mismatch" and item["optionId"] == "C"
        for item in second.findings
    )


def test_question_level_review_failure_has_no_option_id(case):
    topic, quiz, verdict = deepcopy(case)
    verdict["questions"][0]["unambiguous"] = False

    result = evaluate_review(topic, quiz, GroundedReview.model_validate(verdict))

    assert len(result.passed_questions) == 0
    assert result.findings[0]["issueCode"] == "ambiguous_question"
    assert result.findings[0]["optionId"] is None
