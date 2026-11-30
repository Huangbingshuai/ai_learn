"""Independent webpage extraction and evidence-grounded quiz graph."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, NotRequired, TypedDict
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.domain.quizzes import MAX_WHOLE_DOCUMENT_QUESTIONS, Question, Takeaway
from app.domain.topics import EvidenceView, live_topic_key, normalize
from app.worker.ai import AIError
from app.worker.quality import GroundedReview, evaluate_review
from app.worker.search import SearchError, WebpageExtractResult, _validated_webpage_url
from app.worker.webpage_fetch import SafeWebFetcher, WebpageContent

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim

logger = logging.getLogger(__name__)
MIN_PAGE_TEXT_CHARS = 80
MAX_PAGE_TEXT_CHARS = 300_000
MAX_PAGE_EVIDENCE = 128


class WebpageState(TypedDict):
    checkpoint: dict
    question: str
    page: NotRequired[dict]
    evidence: NotRequired[list[dict]]
    topic: NotRequired[dict]
    assessment: NotRequired[dict]
    candidate: NotRequired[dict]
    quiz: NotRequired[dict]
    issues: NotRequired[list[str]]
    result: NotRequired[dict]


@dataclass(frozen=True)
class WebpageContext:
    worker: Worker
    claim: _Claim


def _page_source(checkpoint: dict) -> tuple[str, str, str]:
    source = checkpoint.get("webpage")
    if not isinstance(source, dict) or not isinstance(source.get("url"), str):
        raise AIError("WEBPAGE_INVALID_LINK", "网页作业缺少有效链接。", False)
    url = source["url"]
    question = str(source.get("question") or "")
    scope = source.get("studyScope")
    expected_scope = "FOCUSED" if question else "WHOLE_PAGE"
    if scope != expected_scope:
        raise AIError("WEBPAGE_INVALID_LINK", "网页作业的学习范围无效。", False)
    return url, question, scope


def _extract_from_tavily(worker: Worker, url: str, depth: str) -> WebpageExtractResult:
    try:
        return worker.search.extract_webpage(url, depth=depth)
    except SearchError as error:
        # Keep the error code for diagnostics but never include a submitted URL
        # or provider response in logs/checkpoints.
        return WebpageExtractResult(url, None, "", None, True, error.code)


def _store_extraction(worker: Worker, claim: _Claim, page: WebpageContent, method: str) -> dict:
    text = page.text[:MAX_PAGE_TEXT_CHARS]
    if len(text) < MIN_PAGE_TEXT_CHARS:
        raise AIError(
            "WEBPAGE_CONTENT_UNAVAILABLE",
            "没有读取到足够的网页正文，请粘贴正文或更换链接。",
            False,
        )
    checkpoint = worker._checkpoint(claim)
    _url, _question, scope = _page_source(checkpoint)
    canonical_page_url = _validated_webpage_url(page.url)
    if canonical_page_url is None:
        raise AIError("WEBPAGE_INVALID_LINK", "读取到的网页地址无效。", False)
    extracted = {
        "url": canonical_page_url,
        "title": page.title[:200] or urlsplit(canonical_page_url).hostname or "网页内容",
        "text": text,
        "method": method,
        "scope": scope,
    }
    worker._update_checkpoint(claim, webpageExtraction=extracted)
    return extracted


def fetch_webpage(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    checkpoint = worker._checkpoint(claim)
    url, _question, scope = _page_source(checkpoint)
    cached = checkpoint.get("webpageExtraction")
    if (
        isinstance(cached, dict)
        and cached.get("url")
        and isinstance(cached.get("text"), str)
        and cached.get("scope") == scope
    ):
        return {"page": cached}

    worker._set_phase(claim, "FETCHING_WEBPAGE")
    errors = []
    credits = 0
    basic = _extract_from_tavily(worker, url, "basic")
    if basic.credits is not None:
        credits += basic.credits
    if not basic.failed and len(basic.raw_content.strip()) >= MIN_PAGE_TEXT_CHARS:
        page = WebpageContent(
            basic.requested_url,
            basic.title or urlsplit(url).hostname or "网页内容",
            basic.raw_content,
        )
        extracted = _store_extraction(worker, claim, page, "tavily_basic")
        worker._update_checkpoint(claim, webpageCredits=credits)
        return {"page": extracted}
    if basic.failure_reason:
        errors.append("provider_extract_failed")

    advanced = _extract_from_tavily(worker, url, "advanced")
    if advanced.credits is not None:
        credits += advanced.credits
    if not advanced.failed and len(advanced.raw_content.strip()) >= MIN_PAGE_TEXT_CHARS:
        page = WebpageContent(
            advanced.requested_url,
            advanced.title or basic.title or urlsplit(url).hostname or "网页内容",
            advanced.raw_content,
        )
        extracted = _store_extraction(worker, claim, page, "tavily_advanced")
        worker._update_checkpoint(claim, webpageCredits=credits)
        return {"page": extracted}
    if advanced.failure_reason:
        errors.append("provider_extract_failed")

    worker._set_phase(claim, "EXTRACTING_WEBPAGE")
    try:
        local_page = SafeWebFetcher().extract(url)
    except AIError as error:
        logger.info(
            "Webpage acquisition failed job=%s tavily_failures=%s fallback_code=%s",
            claim.row_id,
            errors[:2],
            error.code,
        )
        raise
    extracted = _store_extraction(worker, claim, local_page, "local_trafilatura")
    worker._update_checkpoint(claim, webpageCredits=credits)
    return {"page": extracted}


def _split_evidence_text(text: str) -> list[str]:
    paragraphs = [re.sub(r"\s+", " ", part).strip() for part in re.split(r"\n+", text)]
    segments: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if not paragraph:
            continue
        while len(paragraph) > 1500:
            if current:
                segments.append(current)
                current = ""
            segments.append(paragraph[:1500])
            paragraph = paragraph[1500:]
        if current and len(current) + len(paragraph) + 1 > 1500:
            segments.append(current)
            current = paragraph
        else:
            current = f"{current} {paragraph}".strip()
    if current:
        segments.append(current)
    return segments[:MAX_PAGE_EVIDENCE]


def _page_evidence(page: dict) -> list[dict]:
    segments = _split_evidence_text(page["text"])
    evidence = [
        {
            "evidenceId": f"wp{index + 1:03d}",
            "sourceTitle": page["title"][:200] or "网页内容",
            "sourceType": "webpage",
            "sourceOrganization": "网页正文",
            "sourceUrl": page["url"],
            "text": text,
        }
        for index, text in enumerate(segments)
    ]
    _validate_bound_evidence(evidence, page["url"])
    if not evidence:
        raise AIError("WEBPAGE_CONTENT_UNAVAILABLE", "没有可用于出题的网页正文。", False)
    return evidence


def _validate_bound_evidence(evidence: list[dict], source_url: str) -> None:
    if not isinstance(evidence, list) or not evidence:
        raise AIError("WEBPAGE_INVALID_EVIDENCE", "网页正文来源校验失败。", False)
    ids = set()
    try:
        for item in evidence:
            validated = EvidenceView.model_validate(item)
            if validated.sourceType != "webpage" or validated.sourceUrl != source_url:
                raise ValueError("Evidence is not bound to the fetched page")
            if validated.evidenceId in ids:
                raise ValueError("Evidence IDs must be unique")
            ids.add(validated.evidenceId)
    except (TypeError, ValueError) as error:
        raise AIError("WEBPAGE_INVALID_EVIDENCE", "网页正文来源校验失败。", False) from error


def prepare_evidence(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    worker._set_phase(claim, "EXTRACTING_WEBPAGE")
    checkpoint = worker._checkpoint(claim)
    page = state.get("page") or checkpoint.get("webpageExtraction")
    if not isinstance(page, dict) or not isinstance(page.get("text"), str):
        raise AIError("WEBPAGE_CONTENT_UNAVAILABLE", "网页正文检查点不可用，请重新提交链接。", False)
    cached = checkpoint.get("webpageEvidence")
    if isinstance(cached, list) and cached:
        evidence = cached
    else:
        evidence = _page_evidence(page)
        worker._update_checkpoint(claim, webpageEvidence=evidence)
    _validate_bound_evidence(evidence, page["url"])
    return {"page": page, "evidence": evidence}


def assess_webpage(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    page = state.get("page") or worker._checkpoint(claim).get("webpageExtraction")
    evidence = state.get("evidence") or worker._checkpoint(claim).get("webpageEvidence") or []
    url, question, scope = _page_source(worker._checkpoint(claim))
    if not page or not evidence:
        raise AIError("WEBPAGE_INVALID_EVIDENCE", "网页证据与作业来源不匹配。", False)
    _validate_bound_evidence(evidence, page["url"])
    assessment = worker._model_call(
        claim,
        worker.ai.assess_webpage_evidence,
        question,
        question or "学习该网页正文中清晰呈现的主要知识",
        evidence,
        phase="EXTRACTING_WEBPAGE",
    )
    source_ids = {item["evidenceId"] for item in evidence}
    relevant = set(assessment.get("relevantEvidenceIds", []))
    points = assessment.get("supportedPoints", [])
    if (
        not assessment.get("isRelevant")
        or not relevant
        or not points
        or not relevant <= source_ids
        or any(not set(point.get("evidenceIds", [])) <= relevant for point in points)
    ):
        raise AIError(
            "WEBPAGE_EVIDENCE_INSUFFICIENT",
            "网页正文没有足够清晰且互不重复的考点，请粘贴正文或更换链接。",
            False,
        )
    relevant_evidence = [item for item in evidence if item["evidenceId"] in relevant]
    learning_points = []
    seen = set()
    for point in points:
        normalized = normalize(point.get("point", ""))
        point_ids = list(dict.fromkeys(point.get("evidenceIds", [])))
        if normalized and normalized not in seen and point_ids:
            seen.add(normalized)
            learning_points.append({"point": point["point"], "evidenceIds": point_ids})
    if not learning_points:
        raise AIError(
            "WEBPAGE_EVIDENCE_INSUFFICIENT",
            "网页正文没有足够清晰且互不重复的考点。",
            False,
        )
    title = page["title"][:200] or urlsplit(url).hostname or "网页内容"
    original_input = f"{url} {question}".strip()
    if len(original_input) > 300:
        original_input = url if len(url) <= 300 else ""
    topic = {
        "topicKey": live_topic_key(title),
        "title": title,
        "originalInput": original_input or None,
        "version": "webpage-v1",
        "sourceType": "WEBPAGE",
        "scope": question or "学习网页正文中清晰呈现的主要知识",
        "studyScope": scope,
        "maximumQuestions": MAX_WHOLE_DOCUMENT_QUESTIONS,
        "learningPoints": learning_points[:MAX_WHOLE_DOCUMENT_QUESTIONS],
        "evidence": relevant_evidence,
    }
    worker._update_checkpoint(claim, webpageTopic=topic)
    return {"topic": topic, "assessment": assessment, "evidence": relevant_evidence}


def generate_webpage_quiz(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    topic = state.get("topic") or worker._checkpoint(claim).get("webpageTopic")
    if not isinstance(topic, dict):
        raise AIError("WEBPAGE_EVIDENCE_INSUFFICIENT", "网页考点检查点不可用，请重新提交链接。", False)
    count = min(MAX_WHOLE_DOCUMENT_QUESTIONS, len(topic.get("learningPoints", [])))
    if count < 1:
        raise AIError("WEBPAGE_EVIDENCE_INSUFFICIENT", "网页正文没有可用于出题的考点。", False)
    cached = worker._checkpoint(claim).get("webpageCandidate")
    if isinstance(cached, dict):
        return {"topic": topic, "candidate": cached}
    candidate = worker._model_call(
        claim,
        worker.ai.generate_rag_grounded,
        topic,
        count,
        slots_needed=2,
        phase="GENERATING",
        operation_kwargs={"maximum_questions": MAX_WHOLE_DOCUMENT_QUESTIONS},
    )
    worker._update_checkpoint(claim, webpageCandidate=candidate)
    return {"topic": topic, "candidate": candidate}


def _keep_valid_items(topic: dict, raw: dict) -> dict:
    source_ids = {item["evidenceId"] for item in topic["evidence"]}
    questions = []
    seen_ids: set[str] = set()
    seen_stems: set[str] = set()
    for item in raw.get("questions", []) if isinstance(raw, dict) else []:
        try:
            question = Question.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError):
            continue
        stem = normalize(question["stem"])
        citations = question["evidenceIds"]
        if (
            not stem
            or stem in seen_stems
            or question["questionId"] in seen_ids
            or not citations
            or len(citations) != len(set(citations))
            or not set(citations) <= source_ids
        ):
            continue
        seen_ids.add(question["questionId"])
        seen_stems.add(stem)
        questions.append(question)
    takeaways = []
    for item in raw.get("takeaways", []) if isinstance(raw, dict) else []:
        try:
            takeaway = Takeaway.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError):
            continue
        if set(takeaway["evidenceIds"]) <= source_ids:
            takeaways.append(takeaway)
    return {**raw, "questions": questions, "takeaways": takeaways[:8]}


def _isolate_review(quiz: dict, review: GroundedReview) -> GroundedReview:
    payload = review.model_dump(by_alias=True)
    question_ids = [item["questionId"] for item in quiz["questions"]]
    verdicts = {
        item["questionId"]: item
        for item in payload.get("questions", [])
        if item.get("questionId") in question_ids
    }
    payload["questions"] = [
        verdicts.get(question_id)
        or {
            "questionId": question_id,
            "learningValue": False,
            "unambiguous": False,
            "options": [],
            "duplicateOf": None,
        }
        for question_id in question_ids
    ]
    count = len(quiz["takeaways"])
    takeaways = {item["index"]: item for item in payload.get("takeaways", []) if item.get("index") in range(count)}
    payload["takeaways"] = [takeaways.get(index) or {"index": index, "citations": []} for index in range(count)]
    return GroundedReview.model_validate(payload)


def _review_once(worker, claim, topic: dict, quiz: dict):
    worker._set_phase(claim, "VERIFYING")
    verdict = worker._model_call(
        claim,
        worker.ai.review_grounded,
        topic,
        quiz,
        slots_needed=2,
        phase="VERIFYING",
    )
    return evaluate_review(
        topic,
        quiz,
        _isolate_review(quiz, GroundedReview.model_validate(verdict)),
        known_question_ids=[item["questionId"] for item in quiz["questions"]],
    )


def review_webpage_quiz(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    topic = state.get("topic") or worker._checkpoint(claim).get("webpageTopic")
    raw = state.get("candidate") or worker._checkpoint(claim).get("webpageCandidate")
    if not isinstance(topic, dict) or not isinstance(raw, dict):
        raise AIError("WEBPAGE_EVIDENCE_INSUFFICIENT", "网页题目检查点不完整。", False)
    candidate = _keep_valid_items(topic, raw)
    quiz, _issues = worker._validate_structure(
        topic,
        candidate,
        allow_partial=True,
        minimum_questions=1,
        maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
        strict_options=False,
    )
    if quiz is None:
        raise AIError(
            "WEBPAGE_QUALITY_FAILED",
            "网页证据不足以生成结构完整的题目，请粘贴正文或更换链接。",
            False,
        )
    result = _review_once(worker, claim, topic, quiz)
    approved = result.quiz
    if approved is None and result.passed_questions and result.passed_takeaways:
        approved, _ = worker._validate_structure(
            topic,
            {**quiz, "questions": result.passed_questions, "takeaways": result.passed_takeaways},
            allow_partial=True,
            minimum_questions=1,
            maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
            strict_options=False,
        )
    if approved is None:
        repair_issues = result.issues or ["请修复题目中的证据引用或质量问题。"]
        repaired_raw = worker._model_call(
            claim,
            worker.ai.repair_grounded,
            topic,
            quiz,
            repair_issues,
            slots_needed=2,
            repair=True,
            phase="VERIFYING",
            operation_kwargs={"preserve_unaffected": True, "allow_partial": True},
        )
        repaired_candidate = _keep_valid_items(topic, repaired_raw)
        repaired_quiz, _repair_issues = worker._validate_structure(
            topic,
            repaired_candidate,
            allow_partial=True,
            minimum_questions=1,
            maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
            strict_options=False,
        )
        if repaired_quiz is not None:
            worker._save_candidate(claim, repaired_candidate, corrected=True)
            result = _review_once(worker, claim, topic, repaired_quiz)
            approved = result.quiz
            if approved is None and result.passed_questions and result.passed_takeaways:
                approved, _ = worker._validate_structure(
                    topic,
                    {
                        **repaired_quiz,
                        "questions": result.passed_questions,
                        "takeaways": result.passed_takeaways,
                    },
                    allow_partial=True,
                    minimum_questions=1,
                    maximum_questions=MAX_WHOLE_DOCUMENT_QUESTIONS,
                    strict_options=False,
                )
    if approved is None:
        raise AIError(
            "WEBPAGE_QUALITY_FAILED",
            "没有题目通过网页证据和质量核验，请粘贴正文或更换链接。",
            False,
        )
    cited_evidence_ids = {
        evidence_id
        for item in [*approved["questions"], *approved["takeaways"]]
        for evidence_id in item["evidenceIds"]
    }
    cited_evidence = [
        item for item in topic["evidence"] if item["evidenceId"] in cited_evidence_ids
    ]
    topic = {**topic, "title": approved["title"], "evidence": cited_evidence}
    result = {"topic": topic, "quiz": approved, "evidence": cited_evidence}
    worker._update_checkpoint(claim, webpageApproved=result)
    return result


def finalize_webpage(state: WebpageState, runtime: Runtime[WebpageContext]) -> dict:
    cached = runtime.context.worker._checkpoint(runtime.context.claim).get("webpageApproved")
    if isinstance(cached, dict):
        return cached
    return review_webpage_quiz(state, runtime)


def build_webpage_graph():
    graph = StateGraph(WebpageState, context_schema=WebpageContext)
    graph.add_node("fetch_webpage", fetch_webpage)
    graph.add_node("prepare_evidence", prepare_evidence)
    graph.add_node("assess_webpage", assess_webpage)
    graph.add_node("generate_webpage_quiz", generate_webpage_quiz)
    graph.add_node("review_webpage_quiz", review_webpage_quiz)
    graph.add_node("finalize_webpage", finalize_webpage)
    graph.add_edge(START, "fetch_webpage")
    graph.add_edge("fetch_webpage", "prepare_evidence")
    graph.add_edge("prepare_evidence", "assess_webpage")
    graph.add_edge("assess_webpage", "generate_webpage_quiz")
    graph.add_edge("generate_webpage_quiz", "review_webpage_quiz")
    graph.add_edge("review_webpage_quiz", "finalize_webpage")
    graph.add_edge("finalize_webpage", END)
    return graph.compile()


WEBPAGE_GENERATION_GRAPH = build_webpage_graph()
