from datetime import UTC, datetime

import pytest

from app.api.records import RecordView
from app.domain.quizzes import validate_quiz
from app.domain.topics import EvidenceView
from app.worker.ai import AIError
from app.worker.search import WebpageExtractResult
from app.worker.webpage_fetch import WebpageContent
from app.worker.webpage_workflow import (
    WEBPAGE_GENERATION_GRAPH,
    WebpageContext,
    _keep_valid_items,
    _validate_bound_evidence,
)

URL = "https://example.com/article"
PAGE_TEXT = (
    "缓存是将计算或网络请求的结果保存在更靠近使用者的位置，以便后续请求能够更快地获取数据。"
    "缓存可以降低源站负载并缩短响应时间。缓存失效策略用于控制数据何时需要重新获取。"
)


class FakeSearch:
    def __init__(self, results=None):
        self.results = results or [WebpageExtractResult(URL, "缓存策略", PAGE_TEXT, 1)]
        self.calls = []
        self.search_batch_calls = 0

    def extract_webpage(self, url, *, depth):
        self.calls.append((url, depth))
        index = len(self.calls) - 1
        return self.results[min(index, len(self.results) - 1)]

    def search_batch(self, *_args, **_kwargs):
        self.search_batch_calls += 1
        raise AssertionError("Webpage graph must not call the search workflow")


class FakeAI:
    def assess_webpage_evidence(self, question, scope, evidence):
        assert question == ""
        assert scope == "学习该网页正文中清晰呈现的主要知识"
        return {
            "isRelevant": True,
            "reason": "正文包含可考查的缓存知识。",
            "relevantEvidenceIds": [evidence[0]["evidenceId"]],
            "supportedPoints": [
                {
                    "point": "缓存可以降低源站负载并缩短响应时间。",
                    "evidenceIds": [evidence[0]["evidenceId"]],
                }
            ],
            "needsMoreEvidence": False,
        }

    def generate_rag_grounded(self, topic, count, *, maximum_questions):
        assert topic["sourceType"] == "WEBPAGE"
        assert count == 1
        assert maximum_questions == 24
        evidence_id = topic["evidence"][0]["evidenceId"]
        return {
            "title": "缓存策略",
            "takeaways": [{"text": "缓存可以降低源站负载。", "evidenceIds": [evidence_id]}],
            "questions": [
                {
                    "questionId": "q01",
                    "type": "judge",
                    "stem": "缓存不能降低源站负载。",
                    "options": [
                        {"optionId": "A", "text": "正确"},
                        {"optionId": "B", "text": "错误"},
                    ],
                    "correctOptionIds": ["B"],
                    "explanation": "正文明确说明缓存可以降低源站负载。",
                    "evidenceIds": [evidence_id],
                }
            ],
        }

    def review_grounded(self, topic, quiz):
        evidence_id = topic["evidence"][0]["evidenceId"]
        citation = {"evidenceId": evidence_id, "excerptId": "s1"}
        return {
            "questions": [
                {
                    "questionId": "q01",
                    "learningValue": True,
                    "unambiguous": True,
                    "options": [
                        {
                            "optionId": "A",
                            "status": "excluded",
                            "reason": "正文说明缓存能够降低源站负载。",
                            "citations": [citation],
                        },
                        {
                            "optionId": "B",
                            "status": "supported",
                            "reason": "正文说明缓存能够降低源站负载。",
                            "citations": [citation],
                        },
                    ],
                    "duplicateOf": None,
                }
            ],
            "takeaways": [{"index": 0, "citations": [citation]}],
            "coverageIssue": False,
        }


class FakeWorker:
    def __init__(self, search):
        self.search = search
        self.ai = FakeAI()
        self.checkpoint_data = {
            "inputSource": "webpage_url",
            "routeSource": "WEBPAGE",
            "webpage": {"url": URL, "question": "", "studyScope": "WHOLE_PAGE"},
        }
        self.phases = []

    def _checkpoint(self, _claim):
        return dict(self.checkpoint_data)

    def _update_checkpoint(self, _claim, **values):
        self.checkpoint_data.update(values)

    def _set_phase(self, _claim, phase):
        self.phases.append(phase)

    def _model_call(self, _claim, operation, *args, **kwargs):
        if kwargs.get("phase"):
            self.phases.append(kwargs["phase"])
        return operation(*args, **(kwargs.get("operation_kwargs") or {}))

    def _validate_structure(self, topic, raw, **kwargs):
        try:
            return validate_quiz(raw, topic, **kwargs).model_dump(mode="json", by_alias=True), []
        except ValueError as error:
            return None, [str(error)]


def _invoke(worker):
    return WEBPAGE_GENERATION_GRAPH.invoke(
        {"checkpoint": worker.checkpoint_data, "question": ""},
        {"recursion_limit": 12},
        context=WebpageContext(worker, "job-id"),
    )


def test_webpage_graph_extracts_and_publishes_only_page_grounded_result():
    search = FakeSearch()
    worker = FakeWorker(search)

    result = _invoke(worker)

    assert search.calls == [(URL, "basic")]
    assert search.search_batch_calls == 0
    assert result["topic"]["sourceType"] == "WEBPAGE"
    assert len(result["quiz"]["questions"]) == 1
    assert result["evidence"][0]["sourceType"] == "webpage"
    assert result["evidence"][0]["sourceUrl"] == URL
    serialized_evidence = EvidenceView.model_validate(result["evidence"][0]).model_dump(
        mode="json", by_alias=True
    )
    assert serialized_evidence["evidenceId"] in result["quiz"]["questions"][0]["evidenceIds"]
    assert "FETCHING_WEBPAGE" in worker.phases
    assert "EXTRACTING_WEBPAGE" in worker.phases
    assert "GENERATING" in worker.phases
    assert "VERIFYING" in worker.phases
    assert worker.checkpoint_data["webpageCredits"] == 1


def test_webpage_graph_uses_one_advanced_retry_then_one_local_fallback(monkeypatch):
    search = FakeSearch(
        [
            WebpageExtractResult(URL, None, "", 1, True, "extract_failed"),
            WebpageExtractResult(URL, None, "too short", 2, True, "extract_failed"),
        ]
    )
    worker = FakeWorker(search)
    local_calls = []

    class LocalFetcher:
        def extract(self, url):
            local_calls.append(url)
            return WebpageContent(url, "缓存策略", PAGE_TEXT)

    monkeypatch.setattr("app.worker.webpage_workflow.SafeWebFetcher", LocalFetcher)
    result = _invoke(worker)

    assert search.calls == [(URL, "basic"), (URL, "advanced")]
    assert local_calls == [URL]
    assert result["evidence"][0]["sourceType"] == "webpage"
    assert worker.checkpoint_data["webpageCredits"] == 3


@pytest.mark.parametrize(
    "evidence",
    [
        [{"evidenceId": "wp001", "text": "", "sourceTitle": "页面", "sourceType": "webpage", "sourceUrl": URL}],
        [{"evidenceId": "wp001", "text": "网页正文。", "sourceTitle": "页面", "sourceType": "webpage", "sourceUrl": "https://other.example/page"}],
        [{"evidenceId": "wp001", "text": "网页正文。", "sourceTitle": "页面", "sourceType": "video_asr", "sourceUrl": URL}],
    ],
)
def test_webpage_evidence_rejects_malformed_foreign_and_unsupported_sources(evidence):
    with pytest.raises(AIError) as error:
        _validate_bound_evidence(evidence, URL)
    assert error.value.code == "WEBPAGE_INVALID_EVIDENCE"


def test_webpage_candidate_rejects_uncited_or_foreign_evidence_references():
    evidence = {
        "evidenceId": "wp001",
        "sourceTitle": "缓存策略",
        "sourceType": "webpage",
        "sourceUrl": URL,
        "text": PAGE_TEXT,
    }
    topic = {"evidence": [evidence]}
    uncited = {
        "questionId": "q01",
        "type": "judge",
        "stem": "缓存可以降低源站负载。",
        "options": [{"optionId": "A", "text": "正确"}, {"optionId": "B", "text": "错误"}],
        "correctOptionIds": ["A"],
        "explanation": "正文明确说明缓存可以降低源站负载。",
        "evidenceIds": [],
    }
    foreign = {**uncited, "evidenceIds": ["other_page_evidence"]}

    assert _keep_valid_items(topic, {"questions": [uncited]})["questions"] == []
    assert _keep_valid_items(topic, {"questions": [foreign]})["questions"] == []


def test_webpage_evidence_serializes_through_record_view():
    evidence = {
        "evidenceId": "wp001",
        "text": PAGE_TEXT,
        "sourceTitle": "缓存策略",
        "sourceType": "webpage",
        "sourceOrganization": "网页正文",
        "sourceUrl": URL,
    }
    question = {
        "questionId": "q01",
        "type": "judge",
        "stem": "缓存可以降低源站负载。",
        "options": [{"optionId": "A", "text": "正确"}, {"optionId": "B", "text": "错误"}],
        "index": 0,
        "aiGenerated": True,
    }
    record = RecordView.model_validate(
        {
            "recordId": "record-id",
            "topicTitle": "缓存策略",
            "completedAt": datetime.now(UTC),
            "totalQuestions": 1,
            "correctCount": 1,
            "attemptId": "attempt-id",
            "takeaways": [{"text": "缓存可以降低源站负载。", "evidenceIds": ["wp001"]}],
            "takeawayEvidence": [evidence],
            "answers": [
                {
                    "question": question,
                    "selectedOptionIds": ["A"],
                    "correctOptionIds": ["A"],
                    "isCorrect": True,
                    "explanation": "正文明确说明缓存可以降低源站负载。",
                    "evidence": [evidence],
                    "answeredCount": 1,
                    "totalQuestions": 1,
                    "coinDelta": 0,
                    "coinBalance": 0,
                    "coinSettlementNew": True,
                    "recordId": "record-id",
                }
            ],
            "aiSummary": {"status": "FAILED"},
        }
    )
    serialized = record.model_dump(mode="json", by_alias=True)
    assert serialized["takeawayEvidence"][0]["sourceType"] == "webpage"
    assert serialized["answers"][0]["evidence"][0]["sourceUrl"] == URL
