"""Independent LangGraph route for document-grounded quiz generation."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError
from sqlalchemy import select

from app.db import KnowledgeChunk, KnowledgeDocument
from app.domain.quizzes import (
    MAX_WHOLE_DOCUMENT_QUESTIONS,
    TOTAL_QUESTIONS,
    Question,
    Takeaway,
)
from app.domain.topics import live_topic_key, normalize
from app.worker.ai import AIError
from app.worker.embeddings import embed_texts
from app.worker.knowledge_retrieval import (
    RetrievedChunk,
    expand_adjacent_context,
    retrieve_document_chunks,
)
from app.worker.quality import GroundedReview, evaluate_review

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim

logger = logging.getLogger(__name__)


class RAGState(TypedDict):
    user_id: str
    document_id: str
    question: str
    checkpoint: dict
    query_rewrite: NotRequired[dict]
    queries: NotRequired[list[str]]
    query_vectors: NotRequired[list[list[float]]]
    retrieved: NotRequired[list[dict]]
    retrieval_round: NotRequired[int]
    assessment: NotRequired[dict]
    topic: NotRequired[dict]
    candidate: NotRequired[dict]
    quiz: NotRequired[dict]
    issues: NotRequired[list[str]]
    repaired: NotRequired[bool]
    evidence: NotRequired[list[dict]]
    study_scope: NotRequired[str]
    document_name: NotRequired[str]
    document_chunks: NotRequired[list[dict]]
    document_chunk_count: NotRequired[int]
    document_planned_points: NotRequired[list[dict]]


@dataclass(frozen=True)
class RAGContext:
    worker: Worker
    claim: _Claim


def _insufficient(message: str = "所选资料与问题关联不足，暂时无法根据这份资料出题。") -> AIError:
    return AIError("RAG_EVIDENCE_INSUFFICIENT", message, False)


def resolve_study_scope(question: str, classification: dict | None) -> str:
    if not question.strip():
        return "WHOLE_DOCUMENT"
    if not isinstance(classification, dict):
        return "FOCUSED"
    scope = classification.get("scope")
    confidence = classification.get("confidence")
    if (
        scope in {"FOCUSED", "WHOLE_DOCUMENT"}
        and isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and confidence >= 0.7
    ):
        return scope
    return "FOCUSED"


def select_study_scope(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    checkpoint = state["checkpoint"]
    existing = checkpoint.get("ragStudyScope")
    if existing in {"FOCUSED", "WHOLE_DOCUMENT"}:
        return {"study_scope": existing}

    question = state.get("question", "")
    if not question.strip():
        scope = "WHOLE_DOCUMENT"
    else:
        worker, claim = runtime.context.worker, runtime.context.claim
        classification = worker._model_call(
            claim,
            worker.ai.classify_rag_study_scope,
            question,
            slots_needed=2,
            phase="RESOLVING_TOPIC",
        )
        scope = resolve_study_scope(question, classification)

    runtime.context.worker._update_checkpoint(
        runtime.context.claim,
        ragStudyScope=scope,
        ragOriginalQuestion=question,
        routeSource="RAG",
    )
    return {"study_scope": scope}


def route_after_study_scope(state: RAGState) -> str:
    return "whole_document" if state.get("study_scope") == "WHOLE_DOCUMENT" else "focused"


def load_document_chunks(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    worker._set_reading_sources(claim)
    with worker.sessions() as session:
        document = session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == state["document_id"],
                KnowledgeDocument.user_id == state["user_id"],
                KnowledgeDocument.status == "READY",
            )
        )
        if document is None:
            raise _insufficient("所选资料已不可用，请重新选择资料后再试。")
        rows = session.scalars(
            select(KnowledgeChunk)
            .where(
                KnowledgeChunk.document_id == state["document_id"],
                KnowledgeChunk.user_id == state["user_id"],
            )
            .order_by(KnowledgeChunk.chunk_index)
        ).all()
        chunks = [
            {
                "chunkId": row.id,
                "documentId": document.id,
                "documentName": document.filename,
                "chunkIndex": row.chunk_index,
                "location": row.location,
                "text": row.content,
            }
            for row in rows
            if row.content and row.content.strip()
        ]
    if not chunks:
        raise AIError(
            "RAG_DOCUMENT_EMPTY", "所选资料没有可读取的正文内容，暂时无法生成题目。", False
        )
    return {
        "document_name": document.filename,
        "document_chunks": chunks,
        "document_chunk_count": len(chunks),
    }


def _document_batches(chunks: list[dict]) -> list[list[dict]]:
    batches: list[list[dict]] = []
    current: list[dict] = []
    current_chars = 0
    for chunk in chunks:
        size = len(chunk["text"])
        if current and (len(current) >= 12 or current_chars + size > 12000):
            batches.append(current)
            current, current_chars = [], 0
        current.append(chunk)
        current_chars += size
    if current:
        batches.append(current)
    return batches


def plan_document_coverage(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    chunks = state["document_chunks"]
    batches = _document_batches(chunks)
    cached = state["checkpoint"].get("ragDocumentPlans")
    batch_keys = [
        sha256("|".join(item["chunkId"] for item in batch).encode()).hexdigest()[:24]
        for batch in batches
    ]
    expected_keys = set(batch_keys)
    plans = (
        {key: value for key, value in cached.items() if key in expected_keys}
        if isinstance(cached, dict)
        else {}
    )
    chunk_by_evidence = {f"d_{chunk['chunkId']}": chunk for chunk in chunks}

    completed_batch_keys = set(plans)
    worker._update_checkpoint(
        claim,
        ragDocumentPlans=plans,
        ragCoverageProgress={
            "completedBatches": len(completed_batch_keys),
            "totalBatches": len(batches),
        },
    )
    for batch, batch_key in zip(batches, batch_keys, strict=True):
        if batch_key in plans:
            continue
        prompt_chunks = [
            {
                "evidenceId": f"d_{item['chunkId']}",
                "chunkIndex": item["chunkIndex"],
                "location": item["location"],
                "text": item["text"],
            }
            for item in batch
        ]
        result = worker._model_call(
            claim,
            worker.ai.plan_rag_document_batch,
            prompt_chunks,
            state.get("question", ""),
            slots_needed=1,
            phase="READING_SOURCES",
        )
        allowed = {item["evidenceId"] for item in prompt_chunks}
        points = result.get("supportedPoints")
        if not isinstance(points, list) or any(
            not isinstance(point, dict)
            or not isinstance(point.get("point"), str)
            or not point["point"].strip()
            or not isinstance(point.get("evidenceIds"), list)
            or not set(point["evidenceIds"])
            or not set(point["evidenceIds"]) <= allowed
            for point in points
        ):
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料考点规划结果无效，请稍后重试。", True)
        plans[batch_key] = {"chunkIds": [item["chunkId"] for item in batch], "points": points}
        completed_batch_keys.add(batch_key)
        worker._update_checkpoint(
            claim,
            ragDocumentPlans=plans,
            ragCoverageProgress={
                "completedBatches": len(completed_batch_keys),
                "totalBatches": len(batches),
            },
        )

    merged: dict[str, dict] = {}
    for plan in plans.values():
        for point in plan.get("points", []):
            normalized = " ".join(str(point["point"]).split()).casefold()
            if normalized in merged:
                existing = merged[normalized]
                existing["evidenceIds"] = list(
                    dict.fromkeys([*existing["evidenceIds"], *point["evidenceIds"]])
                )
            else:
                merged[normalized] = {**point}
    ordered_points = list(merged.values())
    ordered_points.sort(
        key=lambda point: min(
            chunk_by_evidence[item]["chunkIndex"] for item in point["evidenceIds"]
        )
    )
    if len(ordered_points) > 24:
        # Pick across the complete source order so a dense opening section cannot
        # crowd out later chapters when the document has more than 24 concepts.
        total = len(ordered_points)
        selected_indexes = {min(total - 1, int((index + 0.5) * total / 24)) for index in range(24)}
        ordered_points = [
            point for index, point in enumerate(ordered_points) if index in selected_indexes
        ]
    if not ordered_points:
        raise _insufficient("整份资料中没有足够清晰且互不重复的考点，暂时无法出题。")
    return {"document_planned_points": ordered_points}


def prepare_whole_document_quiz(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    chunks_by_id = {item["chunkId"]: item for item in state["document_chunks"]}
    # Keep evidence compact enough for generation and blind review, while every
    # selected point retains at least one directly supporting source chunk.
    evidence_ids = list(
        dict.fromkeys(
            evidence_id
            for point in state["document_planned_points"]
            for evidence_id in point.get("evidenceIds", [])[:2]
        )
    )
    evidence_limit = runtime.context.worker.settings.document_context_max_chars
    per_item_limit = max(300, evidence_limit // max(1, len(evidence_ids)))
    evidence = []
    for evidence_id in evidence_ids:
        chunk = chunks_by_id.get(evidence_id.removeprefix("d_"))
        if chunk is None:
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料考点引用无效，请稍后重试。", True)
        evidence.append(
            {
                "evidenceId": evidence_id,
                "sourceTitle": chunk["documentName"],
                "sourceType": "document",
                "sourceOrganization": "个人知识库",
                "sourceUrl": None,
                "location": chunk["location"],
                "chunkIndex": chunk["chunkIndex"],
                "text": chunk["text"][: min(1600, per_item_limit)],
            }
        )
    document_name = state["document_name"]
    scope = state.get("question", "").strip() or f"系统学习整份《{document_name}》"
    topic = {
        "topicKey": live_topic_key(document_name),
        "title": document_name[:100],
        "version": "rag-v2",
        "scope": scope[:240],
        "originalInput": state.get("question", ""),
        "evidence": evidence,
        "studyScope": "WHOLE_DOCUMENT",
        "maximumQuestions": MAX_WHOLE_DOCUMENT_QUESTIONS,
        "learningPoints": state["document_planned_points"],
    }
    return {
        "topic": topic,
        "candidate": {"questionCount": len(state["document_planned_points"])},
        "evidence": evidence,
    }


def rewrite_query(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    checkpoint = state["checkpoint"]
    rewrite = checkpoint.get("ragQueryRewrite")
    if not isinstance(rewrite, dict):
        worker, claim = runtime.context.worker, runtime.context.claim
        rewrite = worker._model_call(
            claim,
            worker.ai.rewrite_retrieval_query,
            state["question"],
            slots_needed=4,
            phase="RESOLVING_TOPIC",
        )
        worker._update_checkpoint(claim, ragQueryRewrite=rewrite, routeSource="RAG")
    rewrite = _preserve_explicit_scope(state["question"], rewrite)
    queries = list(dict.fromkeys([*rewrite.get("queries", []), state["question"]]))[:4]
    if not queries:
        raise _insufficient("问题暂时无法整理成有效的资料检索条件，请换一种问法。")
    try:
        vectors = embed_texts(runtime.context.worker.settings, queries)
    except Exception as error:
        raise AIError("EMBEDDING_FAILED", "资料检索暂时不可用，请稍后重试。", True) from error
    return {"query_rewrite": rewrite, "queries": queries, "query_vectors": vectors}


def _preserve_explicit_scope(question: str, rewrite: dict) -> dict:
    combined = " ".join(
        [str(rewrite.get("scope", "")), *map(str, rewrite.get("queries", []))]
    ).casefold()
    explicit_terms = re.findall(r"\b[A-Za-z][A-Za-z0-9._+-]*\b|\d{2,}", question)
    qualifiers = (
        "不包括",
        "不包含",
        "仅限",
        "只讨论",
        "至少",
        "最多",
        "不超过",
        "之前",
        "之后",
        "区别",
        "对比",
    )
    missing_term = any(term.casefold() not in combined for term in explicit_terms)
    missing_qualifier = any(marker in question and marker not in combined for marker in qualifiers)
    if missing_term or missing_qualifier:
        # Keep a constraint-heavy or underspecified colloquial question verbatim;
        # the original question is also always searched below.
        return {"scope": question[:240], "queries": [question[:120]]}
    return rewrite


def retrieve_evidence(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    worker._set_reading_sources(claim)
    return _retrieve(state, worker, top_k=worker.settings.document_retrieval_top_k)


def _retrieve(state: RAGState, worker: Worker, *, top_k: int) -> dict:
    retrieved: dict[str, RetrievedChunk] = {
        item["chunkId"]: RetrievedChunk(
            chunk_id=item["chunkId"],
            document_id=item["documentId"],
            document_name=item["documentName"],
            content=item["text"],
            location=item["location"],
            chunk_index=item["chunkIndex"],
            score=item["score"],
        )
        for item in state.get("retrieved", [])
    }
    with worker.sessions() as session:
        document = session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == state["document_id"],
                KnowledgeDocument.user_id == state["user_id"],
                KnowledgeDocument.status == "READY",
            )
        )
        if document is None:
            raise _insufficient("所选资料已不可用，请重新选择资料后再试。")
        for query, vector in zip(state["queries"], state["query_vectors"], strict=True):
            matches = retrieve_document_chunks(
                session,
                user_id=state["user_id"],
                document_id=state["document_id"],
                query=query,
                query_embedding=vector,
                limit=top_k,
                candidate_limit=worker.settings.document_retrieval_max_chunks,
            )
            for match in matches:
                current = retrieved.get(match.chunk_id)
                if current is None or match.score > current.score:
                    retrieved[match.chunk_id] = match
            for context_chunk in expand_adjacent_context(
                session,
                user_id=state["user_id"],
                document_id=state["document_id"],
                hits=matches,
                max_chunks=worker.settings.document_retrieval_max_chunks,
            ):
                current = retrieved.get(context_chunk.chunk_id)
                if current is None or context_chunk.score > current.score:
                    retrieved[context_chunk.chunk_id] = context_chunk
    ordered = sorted(retrieved.values(), key=lambda item: (-item.score, item.chunk_index))
    cap = worker.settings.document_retrieval_max_chunks
    deduplicated: list[RetrievedChunk] = []
    normalized_seen: list[str] = []
    for item in ordered:
        normalized = re.sub(r"\s+", " ", item.content).strip().casefold()
        if not normalized or any(
            normalized == seen or normalized in seen or seen in normalized
            for seen in normalized_seen
        ):
            continue
        normalized_seen.append(normalized)
        deduplicated.append(item)
        if len(deduplicated) >= cap:
            break
    ordered = deduplicated
    if not ordered:
        raise _insufficient()
    return {
        "retrieved": [
            {
                "chunkId": item.chunk_id,
                "documentId": item.document_id,
                "documentName": item.document_name,
                "text": item.content,
                "location": item.location,
                "chunkIndex": item.chunk_index,
                "score": item.score,
            }
            for item in ordered
        ],
        "retrieval_round": top_k,
    }


def assess_evidence(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    evidence = _evidence_payload(state["retrieved"], worker.settings.document_context_max_chars)
    if not evidence:
        raise _insufficient()
    rewrite = state["query_rewrite"]
    assessment = worker._model_call(
        claim,
        worker.ai.assess_rag_evidence,
        state["question"],
        rewrite["scope"],
        evidence,
        slots_needed=3,
        phase="READING_SOURCES",
    )
    by_id = {item["evidenceId"] for item in evidence}
    if not set(assessment["relevantEvidenceIds"]) <= by_id:
        raise AIError("PROVIDER_INVALID_OUTPUT", "资料关联核验结果无效，请稍后重试。", True)
    supported = assessment["supportedPoints"]
    seen_points = set()
    for point in supported:
        if not set(point["evidenceIds"]) <= by_id:
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料关联核验结果无效，请稍后重试。", True)
        normalized = " ".join(point["point"].split()).casefold()
        if normalized in seen_points:
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料核验返回了重复考点，请稍后重试。", True)
        seen_points.add(normalized)
    if not assessment["isRelevant"] or not assessment["relevantEvidenceIds"]:
        return {"assessment": assessment, "issues": ["所选资料与问题关联不足。"]}
    if not supported:
        return {"assessment": assessment, "issues": ["资料中没有足够清晰的独立知识点。"]}
    return {"assessment": assessment, "issues": []}


def after_assessment(state: RAGState) -> str:
    if state["issues"]:
        return "fail"
    if state["assessment"].get("needsMoreEvidence") and state["retrieval_round"] < min(
        state["retrieval_round"] * 2,
        32,
    ):
        return "expand_retrieval"
    return "prepare_quiz"


def expand_retrieval(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker = runtime.context.worker
    prior_ids = {item["chunkId"] for item in state["retrieved"]}
    next_k = min(state["retrieval_round"] * 2, worker.settings.document_retrieval_max_chunks)
    if next_k <= state["retrieval_round"]:
        return {"issues": ["资料中没有找到更多可用依据。"]}
    result = _retrieve(state, worker, top_k=next_k)
    new_items = [item for item in result["retrieved"] if item["chunkId"] not in prior_ids]
    if not new_items:
        return {**result, "issues": ["扩大检索后没有获得新的有效依据。"]}
    return result


def route_after_expand(state: RAGState) -> str:
    if state.get("issues"):
        if state.get("assessment", {}).get("supportedPoints"):
            return "prepare_quiz"
        return "fail"
    return "assess_evidence"


def prepare_quiz(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker = runtime.context.worker
    evidence = _evidence_payload(state["retrieved"], worker.settings.document_context_max_chars)
    relevant_ids = set(state["assessment"]["relevantEvidenceIds"])
    evidence = [item for item in evidence if item["evidenceId"] in relevant_ids]
    if not evidence:
        raise _insufficient()
    rewrite = state["query_rewrite"]
    with worker.sessions() as session:
        document = session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == state["document_id"],
                KnowledgeDocument.user_id == state["user_id"],
            )
        )
    if document is None:
        raise _insufficient("所选资料已删除，无法继续生成。")
    topic = {
        "topicKey": live_topic_key(rewrite["scope"]),
        "title": rewrite["scope"][:100],
        "version": "rag-v1",
        "scope": rewrite["scope"][:240],
        "originalInput": state["question"],
        "evidence": evidence,
    }
    count = len(state["assessment"]["supportedPoints"])
    return {"topic": topic, "candidate": {"questionCount": count}, "evidence": evidence}


def generate_quiz(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    question_count = state["candidate"]["questionCount"]
    topic = state["topic"]
    raw = worker._model_call(
        claim,
        worker.ai.generate_rag_grounded,
        topic,
        question_count,
        slots_needed=2,
        phase="GENERATING",
        operation_kwargs={
            "maximum_questions": MAX_WHOLE_DOCUMENT_QUESTIONS
            if topic.get("studyScope") == "WHOLE_DOCUMENT"
            else TOTAL_QUESTIONS
        },
    )
    return {"candidate": raw}


def _keep_structurally_valid_items(topic: dict, raw: dict) -> dict:
    if not isinstance(raw, dict):
        return raw
    source_ids = {item["evidenceId"] for item in topic.get("evidence", [])}
    valid_questions = []
    seen_ids: set[str] = set()
    seen_stems: set[str] = set()
    raw_questions = raw.get("questions")
    if not isinstance(raw_questions, list):
        raw_questions = []
    for item in raw_questions:
        try:
            question = Question.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError) as error:
            question_id = item.get("questionId") if isinstance(item, dict) else None
            details = (
                [{"loc": issue["loc"], "type": issue["type"]} for issue in error.errors()]
                if isinstance(error, ValidationError)
                else [type(error).__name__]
            )
            logger.info(
                "RAG question excluded candidate question_id=%s validation=%s",
                question_id,
                details,
            )
            continue
        question_id = question["questionId"]
        stem = normalize(question["stem"])
        citations = question["evidenceIds"]
        if (
            question_id in seen_ids
            or not stem
            or stem in seen_stems
            or not citations
            or len(citations) != len(set(citations))
            or not set(citations) <= source_ids
        ):
            continue
        seen_ids.add(question_id)
        seen_stems.add(stem)
        valid_questions.append(question)

    valid_takeaways = []
    raw_takeaways = raw.get("takeaways")
    if not isinstance(raw_takeaways, list):
        raw_takeaways = []
    for item in raw_takeaways:
        try:
            takeaway = Takeaway.model_validate(item).model_dump(mode="json")
        except (TypeError, ValueError):
            continue
        citations = takeaway["evidenceIds"]
        if len(citations) == len(set(citations)) and set(citations) <= source_ids:
            valid_takeaways.append(takeaway)

    return {**raw, "questions": valid_questions, "takeaways": valid_takeaways[:8]}


def validate_candidate(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    candidate = _keep_structurally_valid_items(state["topic"], state["candidate"])
    quiz, issues = runtime.context.worker._validate_structure(
        state["topic"],
        candidate,
        allow_partial=True,
        minimum_questions=1,
        maximum_questions=int(state["topic"].get("maximumQuestions", TOTAL_QUESTIONS)),
        strict_options=False,
    )
    if quiz is None:
        logger.warning(
            "RAG candidate could not be validated job=%s issues=%s",
            runtime.context.claim.row_id,
            issues[:8],
        )
        raise AIError(
            "GENERATION_QUALITY_FAILED",
            "资料依据不足以生成结构完整且可核验的题目。请换个问题或选择其他资料。",
            True,
        )
    return {"candidate": quiz, "quiz": quiz, "issues": issues}


def _isolate_rag_review_items(quiz: dict, verdict: GroundedReview) -> GroundedReview:
    """Treat missing review rows as failed items without discarding their peers."""
    payload = verdict.model_dump(by_alias=True)
    question_ids = [item["questionId"] for item in quiz["questions"]]
    seen_questions: dict[str, dict] = {}
    for item in payload.get("questions", []):
        question_id = item.get("questionId")
        if question_id in question_ids and question_id not in seen_questions:
            seen_questions[question_id] = item
    payload["questions"] = [
        seen_questions.get(question_id)
        or {
            "questionId": question_id,
            "learningValue": False,
            "unambiguous": False,
            "options": [],
            "duplicateOf": None,
        }
        for question_id in question_ids
    ]

    takeaway_indexes = list(range(len(quiz["takeaways"])))
    seen_takeaways: dict[int, dict] = {}
    for item in payload.get("takeaways", []):
        index = item.get("index")
        if index in takeaway_indexes and index not in seen_takeaways:
            seen_takeaways[index] = item
    payload["takeaways"] = [
        seen_takeaways.get(index) or {"index": index, "citations": []} for index in takeaway_indexes
    ]
    return GroundedReview.model_validate(payload)


def review_candidate(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    verdict = worker._model_call(
        claim,
        worker.ai.review_grounded,
        state["topic"],
        state["quiz"],
        slots_needed=1 if state.get("repaired", False) else 2,
        phase="VERIFYING",
    )
    parsed_verdict = GroundedReview.model_validate(verdict)
    isolated_verdict = _isolate_rag_review_items(state["quiz"], parsed_verdict)
    result = evaluate_review(
        state["topic"],
        state["quiz"],
        isolated_verdict,
        known_question_ids=[item["questionId"] for item in state["quiz"]["questions"]],
    )
    reviewed_quiz = result.quiz
    if reviewed_quiz is None and result.passed_questions and result.passed_takeaways:
        # Knowledge-base generation can publish the questions that passed their
        # evidence checks instead of rejecting the entire set for a few weak items.
        partial_quiz, _ = worker._validate_structure(
            state["topic"],
            {
                **state["quiz"],
                "questions": result.passed_questions,
                "takeaways": result.passed_takeaways,
            },
            allow_partial=True,
            minimum_questions=1,
            maximum_questions=int(state["topic"].get("maximumQuestions", TOTAL_QUESTIONS)),
            strict_options=False,
        )
        reviewed_quiz = partial_quiz
    return {
        "quiz": reviewed_quiz or state["quiz"],
        "issues": [] if reviewed_quiz is not None else result.issues,
        "candidate": state["quiz"],
        "repaired": state.get("repaired", False),
    }


def after_review(state: RAGState) -> str:
    if not state["issues"]:
        return "finalize_quiz"
    return "repair_candidate" if not state.get("repaired", False) else "fail"


def repair_candidate(state: RAGState, runtime: Runtime[RAGContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    raw = worker._model_call(
        claim,
        worker.ai.repair_grounded,
        state["topic"],
        state["quiz"],
        state["issues"],
        slots_needed=2,
        repair=True,
        phase="VERIFYING",
        operation_kwargs={"preserve_unaffected": True, "allow_partial": True},
    )
    repaired_candidate = _keep_structurally_valid_items(state["topic"], raw)
    quiz, issues = worker._validate_structure(
        state["topic"],
        repaired_candidate,
        allow_partial=True,
        minimum_questions=1,
        maximum_questions=int(state["topic"].get("maximumQuestions", TOTAL_QUESTIONS)),
        strict_options=False,
    )
    if quiz is None:
        raise AIError("GENERATION_QUALITY_FAILED", "题目未通过资料一致性校验，请重新生成。", True)
    return {"candidate": quiz, "quiz": quiz, "repaired": True, "issues": issues}


def fail_generation(state: RAGState) -> dict:
    message = "所选资料无法支持这个问题，请换个问法或选择相关资料。"
    if state.get("study_scope") == "WHOLE_DOCUMENT":
        message = "整份资料没有题目通过资料核验，暂时无法生成练习。请检查资料内容后重试。"
    elif state.get("issues") and "依据" in state["issues"][0]:
        message = "所选资料中没有足够清晰且互不重复的考点，暂时无法出题。"
    raise _insufficient(message)


def finalize_quiz(state: RAGState) -> dict:
    return {"topic": state["topic"], "quiz": state["quiz"], "evidence": state["evidence"]}


def _evidence_payload(chunks: list[dict], max_chars: int) -> list[dict]:
    evidence: list[dict] = []
    remaining = max_chars
    for chunk in chunks:
        if remaining <= 0:
            break
        text = chunk["text"][: min(1600, remaining)]
        if not text.strip():
            continue
        evidence_id = f"e{len(evidence) + 1:02d}"
        evidence.append(
            {
                "evidenceId": evidence_id,
                "sourceTitle": chunk["documentName"][:200],
                "sourceType": "document",
                "sourceOrganization": "个人知识库",
                "sourceUrl": None,
                "location": chunk["location"],
                "chunkIndex": chunk["chunkIndex"],
                "text": text,
            }
        )
        remaining -= len(text)
    return evidence


def build_focused_rag_graph():
    graph = StateGraph(RAGState, context_schema=RAGContext)
    graph.add_node("rewrite_query", rewrite_query)
    graph.add_node("retrieve_evidence", retrieve_evidence)
    graph.add_node("assess_evidence", assess_evidence)
    graph.add_node("expand_retrieval", expand_retrieval)
    graph.add_node("prepare_quiz", prepare_quiz)
    graph.add_node("generate_quiz", generate_quiz)
    graph.add_node("validate_candidate", validate_candidate)
    graph.add_node("review_candidate", review_candidate)
    graph.add_node("repair_candidate", repair_candidate)
    graph.add_node("fail_generation", fail_generation)
    graph.add_node("finalize_quiz", finalize_quiz)
    graph.add_edge(START, "rewrite_query")
    graph.add_edge("rewrite_query", "retrieve_evidence")
    graph.add_edge("retrieve_evidence", "assess_evidence")
    graph.add_conditional_edges(
        "assess_evidence",
        after_assessment,
        ["expand_retrieval", "prepare_quiz", "fail_generation"],
    )
    graph.add_conditional_edges(
        "expand_retrieval",
        route_after_expand,
        ["assess_evidence", "prepare_quiz", "fail_generation"],
    )
    graph.add_edge("prepare_quiz", "generate_quiz")
    graph.add_edge("generate_quiz", "validate_candidate")
    graph.add_edge("validate_candidate", "review_candidate")
    graph.add_conditional_edges(
        "review_candidate", after_review, ["repair_candidate", "finalize_quiz", "fail_generation"]
    )
    graph.add_edge("repair_candidate", "review_candidate")
    graph.add_edge("finalize_quiz", END)
    graph.add_edge("fail_generation", END)
    return graph.compile()


def build_whole_document_graph():
    graph = StateGraph(RAGState, context_schema=RAGContext)
    graph.add_node("load_document_chunks", load_document_chunks)
    graph.add_node("plan_document_coverage", plan_document_coverage)
    graph.add_node("prepare_quiz", prepare_whole_document_quiz)
    graph.add_node("generate_quiz", generate_quiz)
    graph.add_node("validate_candidate", validate_candidate)
    graph.add_node("review_candidate", review_candidate)
    graph.add_node("repair_candidate", repair_candidate)
    graph.add_node("fail_generation", fail_generation)
    graph.add_node("finalize_quiz", finalize_quiz)
    graph.add_edge(START, "load_document_chunks")
    graph.add_edge("load_document_chunks", "plan_document_coverage")
    graph.add_edge("plan_document_coverage", "prepare_quiz")
    graph.add_edge("prepare_quiz", "generate_quiz")
    graph.add_edge("generate_quiz", "validate_candidate")
    graph.add_edge("validate_candidate", "review_candidate")
    graph.add_conditional_edges(
        "review_candidate", after_review, ["repair_candidate", "finalize_quiz", "fail_generation"]
    )
    graph.add_edge("repair_candidate", "review_candidate")
    graph.add_edge("finalize_quiz", END)
    graph.add_edge("fail_generation", END)
    return graph.compile()


def build_rag_graph():
    graph = StateGraph(RAGState, context_schema=RAGContext)
    graph.add_node("select_study_scope", select_study_scope)
    graph.add_node("focused", build_focused_rag_graph())
    graph.add_node("whole_document", build_whole_document_graph())
    graph.add_edge(START, "select_study_scope")
    graph.add_conditional_edges(
        "select_study_scope",
        route_after_study_scope,
        ["focused", "whole_document"],
    )
    graph.add_edge("focused", END)
    graph.add_edge("whole_document", END)
    return graph.compile()


RAG_GENERATION_GRAPH = build_rag_graph()
