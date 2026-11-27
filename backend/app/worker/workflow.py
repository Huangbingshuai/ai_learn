"""Deterministic quiz generation graph. The worker owns durable job operations."""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.db import utcnow
from app.domain.topics import live_topic_key
from app.worker.ai import AIError
from app.worker.job_search import retrieve_batch
from app.worker.quality import evaluate_review
from app.worker.retrieval import (
    TopicPlan,
    applicable_passages,
    evidence_coverage,
    fallback_search_terms,
    search_terms,
)
from app.worker.search import MAX_PASSAGES, MIN_PASSAGES, SearchError, SearchURL
from app.worker.search_policy import merge_passages

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim

Source = Literal["question", "saved_topic"]
logger = logging.getLogger(__name__)


class GenerationInput(TypedDict):
    source: Source
    topic_input: str | None
    topic_key: str | None
    checkpoint: dict
    repair_started: bool


class GenerationOutput(TypedDict):
    topic: dict
    quiz: dict
    evidence: list[dict]


class GenerationState(GenerationInput):
    topic: NotRequired[dict]
    intent: NotRequired[dict]
    passages: NotRequired[list[dict]]
    evidence_at: NotRequired[str]
    candidate: NotRequired[dict]
    quiz: NotRequired[dict | None]
    issues: NotRequired[list[str]]
    evidence: NotRequired[list[dict]]
    urls: NotRequired[list[SearchURL]]
    search_error: NotRequired[SearchError | None]
    queries: NotRequired[list[str]]
    supplement_mode: NotRequired[Literal["coverage", "review"] | None]
    supplement_done: NotRequired[bool]
    repair_passes: NotRequired[int]
    review_targets: NotRequired[list[str] | None]
    passed_questions: NotRequired[list[dict]]
    passed_takeaways: NotRequired[list[dict]]
    review_findings: NotRequired[list[dict]]
    partial_finalized: NotRequired[bool]


@dataclass(frozen=True)
class GenerationContext:
    worker: "Worker"
    claim: "_Claim"


def prepare_input(state: GenerationState) -> dict:
    checkpoint = state["checkpoint"]
    if state["repair_started"] and not checkpoint.get("corrected"):
        raise AIError("PROVIDER_TIMEOUT", "任务处理超时。", True)
    if "topic" not in checkpoint and not state["topic_input"]:
        raise AIError("SOURCE_INSUFFICIENT", "当前主题的资料无法支持出题。", False)
    cached_topic = checkpoint.get("topic")
    needs_replan = (
        isinstance(cached_topic, dict)
        and not isinstance(cached_topic.get("retrievalPlan"), dict)
    )
    state_updates = {
        "supplement_mode": checkpoint.get("supplementPurpose"),
        "supplement_done": checkpoint.get("supplementDone", False),
        "repair_passes": int(checkpoint.get("repairPasses", 0)),
        "review_targets": checkpoint.get("reviewTargets"),
        "partial_finalized": bool(checkpoint.get("partialFinalized", False)),
    }
    if "candidate" in checkpoint and not needs_replan:
        state_updates["candidate"] = checkpoint["candidate"]
    if checkpoint.get("approvedQuiz") is not None and not needs_replan:
        state_updates.update(quiz=checkpoint["approvedQuiz"], topic=checkpoint["topic"])
    return state_updates


def input_route(state: GenerationState) -> str:
    if state["checkpoint"].get("approvedQuiz") is not None:
        return "finalize_quiz"
    topic = state["checkpoint"].get("topic")
    if isinstance(topic, dict) and isinstance(topic.get("retrievalPlan"), dict):
        return "load_saved_evidence"
    return "resolve_topic"


def load_saved_evidence(state: GenerationState) -> dict:
    return {"topic": state["checkpoint"]["topic"]}


def resolve_topic(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    assert state["topic_input"] is not None
    return {
        "intent": worker._resolve_intent(
            claim,
            state["topic_input"],
            state["checkpoint"],
        )
    }


def search_sources(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    if "selectedPassages" in state["checkpoint"]:
        return {
            "passages": state["checkpoint"]["selectedPassages"],
            "evidence_at": state["checkpoint"]["evidenceAt"],
        }
    plan = TopicPlan.model_validate(state["intent"])
    result = retrieve_batch(worker, claim, plan, "initial", plan.queries)
    return {
        "passages": result.passages,
        "evidence_at": state["checkpoint"].get("evidenceAt") or utcnow().isoformat(),
        "urls": result.urls,
        "search_error": result.error,
    }


def assess_evidence(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    if "topic" in state:
        topic = state["topic"]
        plan = topic.get("retrievalPlan")
        if not isinstance(plan, dict):
            raise AIError("TOPIC_NEEDS_CLARIFICATION", "请重新选择或输入学习主题。", False)
        state = {
            **state,
            "intent": plan,
            "passages": state.get("passages") or topic["evidence"],
            "evidence_at": state.get("evidence_at") or topic["evidenceAt"],
        }
    return assess_grounded_evidence(state, runtime)


def _insufficient_evidence() -> AIError:
    return AIError(
        "SOURCE_INSUFFICIENT",
        "找到的可信资料不足以生成完整题组。请缩小范围或换个主题。",
        False,
    )


def _remaining_budget(context: GenerationContext) -> int:
    worker = context.worker
    with worker.sessions() as session:
        row = worker._owned(session, context.claim)
        return worker._call_limit(row) - row.call_count


def _quality_failure_message(issues: list[str]) -> str:
    details = " ".join(issues)
    if "独立核验结果与拟定答案不一致" in details:
        return "题目答案与原文依据仍不一致，这组题已阻止发布。请重试或更换更明确的主题。"
    if "缺少有效的原文引用" in details:
        return "部分题目缺少可查的原文依据，这组题已阻止发布。请重试或更换主题。"
    if "依据不足或不能可靠判定" in details or "不能仅因资料未提及" in details:
        return "部分选项无法从资料中明确判断，这组题已阻止发布。请重试或缩小主题范围。"
    return "题组未通过质量校验，这组题已阻止发布。请重试或更换主题。"


def _new_supplement(
    runtime: Runtime[GenerationContext], mode: Literal["coverage", "review"], queries: list[str]
) -> dict:
    runtime.context.worker._update_checkpoint(
        runtime.context.claim, supplementPurpose=mode, supplementQueries=queries
    )
    return {"supplement_mode": mode, "queries": queries}


def assess_grounded_evidence(
    state: GenerationState,
    runtime: Runtime[GenerationContext],
) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    plan = TopicPlan.model_validate(state["intent"])
    passages = applicable_passages(plan, state["passages"], utcnow().date())
    logger.info(
        "Evidence candidates task=%s freshness=%s raw=%d applicable=%d minimum=%d",
        claim.row_id,
        plan.freshness,
        len(state["passages"]),
        len(passages),
        MIN_PASSAGES,
    )
    error = state.get("search_error")
    stage = "assessmentAfterSupplement" if state["supplement_done"] else "assessmentInitial"
    assessment = state["checkpoint"].get(stage)
    if assessment is not None and assessment["passages"] != passages:
        assessment = None
    if len(passages) >= MIN_PASSAGES:
        if assessment is None:
            response = worker._model_call(
                claim,
                worker.ai.assess_sources,
                plan.model_dump(),
                passages,
                slots_needed=3,
                phase="READING_SOURCES",
            )
        else:
            response = assessment["response"]
        try:
            coverage = evidence_coverage(plan, passages, response)
        except ValueError:
            raise AIError("PROVIDER_INVALID_OUTPUT", "资料核对未完成，请稍后重试。", True) from None
        source_count = len(
            {
                passage.get("sourceOrganization") or passage["sourceUrl"]
                for passage in coverage.passages
            }
        )
        logger.info(
            "Evidence assessment task=%s adequate=%s conflict=%s selected=%d "
            "covered_focus=%d/%d sources=%d",
            claim.row_id,
            response["adequate"],
            response["conflict"],
            len(coverage.passages),
            len(response["coveredFocus"]),
            len(plan.focusAreas),
            source_count,
        )
        if coverage.adequate:
            topic = {
                "topicKey": state["topic_key"] or live_topic_key(plan.title),
                "title": plan.title,
                "originalInput": state["topic_input"],
                "scope": plan.scope,
                "version": "web-v1",
                "evidence": coverage.passages,
                "evidenceAt": state["evidence_at"],
                "retrievalPlan": plan.model_dump(),
            }
            worker._update_checkpoint(claim, topic=topic)
            return {"topic": topic}
        queries = fallback_search_terms(plan, coverage.queries)
        if assessment is None:
            worker._update_checkpoint(
                claim, **{stage: {"passages": passages, "response": response}}
            )
    else:
        queries = fallback_search_terms(plan)

    if error is not None and error.retryable:
        raise error
    if not state["supplement_done"] and _remaining_budget(runtime.context) >= 3:
        if error is not None and error.status == 429 and not passages:
            raise error
        if state["supplement_mode"] == "coverage":
            return {"queries": state["checkpoint"]["supplementQueries"]}
        return _new_supplement(runtime, "coverage", queries)
    if error is not None and not passages:
        raise error
    raise _insufficient_evidence()


def after_evidence(state: GenerationState) -> str:
    if state["supplement_mode"] and not state["supplement_done"]:
        return "retrieve_more_evidence"
    return "validate_structure" if "candidate" in state else "generate_candidate"


def retrieve_more_evidence(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    mode = state["supplement_mode"]
    topic = state.get("topic")
    plan = TopicPlan.model_validate(topic["retrievalPlan"] if topic else state["intent"])
    queries = state.get("queries") or state["checkpoint"]["supplementQueries"]
    current_passages = topic["evidence"] if topic else state["passages"]
    # When the first search has too few usable passages, spend the remaining
    # retrieval budget on new fallback queries. Extracting the same result URLs
    # often returns the same sparse snippets and prevents a useful second search.
    candidates = []
    result = retrieve_batch(
        worker,
        claim,
        plan,
        "supplement",
        queries,
        urls=candidates,
        phase="READING_SOURCES" if mode == "coverage" else "VERIFYING",
    )
    if result.error and result.error.retryable:
        raise result.error
    additional = applicable_passages(plan, result.passages, utcnow().date())
    stamp = (
        utcnow().isoformat()
        if additional
        else (topic or {}).get("evidenceAt", state.get("evidence_at"))
    )
    if mode == "coverage":
        passages = merge_passages(additional, current_passages)
        worker._update_checkpoint(
            claim,
            supplementDone=True,
            selectedPassages=passages,
            evidenceAt=stamp,
        )
        return {
            "passages": passages,
            "search_error": result.error,
            "supplement_done": True,
            "evidence_at": stamp,
        }
    assert topic is not None
    updated = {
        **topic,
        "evidence": merge_passages(
            current_passages, additional, keep_first_ids=True, limit=MAX_PASSAGES + 6
        ),
    }
    worker._update_checkpoint(claim, topic=updated, supplementDone=True, reviewResult=None)
    return {
        "topic": updated,
        "supplement_done": True,
        "checkpoint": {**state["checkpoint"], "reviewResult": None},
    }


def after_supplement(state: GenerationState) -> str:
    return "validate_structure" if state["supplement_mode"] == "review" else "assess_evidence"


def generate_candidate(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    raw = worker._model_call(claim, worker.ai.generate_grounded, state["topic"], slots_needed=2)
    worker._save_candidate(claim, raw, corrected=False)
    return {"candidate": raw}


def validate_structure(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    quiz, issues = runtime.context.worker._validate_structure(
        state["topic"], state["candidate"], allow_partial=state.get("partial_finalized", False)
    )
    return {"quiz": quiz, "issues": issues}


def after_structure(state: GenerationState) -> str:
    if state.get("partial_finalized") and not state["issues"]:
        return "finalize_quiz"
    return "repair_candidate" if state["issues"] else "review_candidate"


def review_candidate(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    assert state["quiz"] is not None
    previous = state["checkpoint"].get("reviewResult")
    review_checkpoint = state["checkpoint"]
    if previous is None:
        full_quiz = state["quiz"]
        question_by_id = {
            question["questionId"]: question for question in full_quiz["questions"]
        }
        frozen = state["checkpoint"].get("frozenReview") or {}
        if not isinstance(frozen, dict):
            frozen = {}
        frozen_questions = {
            question["questionId"]: question
            for question in frozen.get("passedQuestions", [])
            if isinstance(question, dict) and isinstance(question.get("questionId"), str)
        }
        frozen_snapshots = frozen.get("questionSnapshots", {})
        if not isinstance(frozen_snapshots, dict):
            frozen_snapshots = {}
        frozen_takeaways = frozen.get("passedTakeaways", [])
        review_targets = state.get("review_targets")
        review_quiz = full_quiz
        locked_questions: dict[str, dict] = {}
        targeted_review = False
        if isinstance(review_targets, list) and review_targets and frozen_questions:
            target_ids = set(review_targets)
            non_target_ids = set(question_by_id) - target_ids
            retained_ids = {
                question_id
                for question_id in non_target_ids
                if frozen_snapshots.get(question_id) == question_by_id[question_id]
                and question_id in frozen_questions
            }
            if (
                target_ids <= question_by_id.keys()
                and retained_ids == non_target_ids
                and len(frozen_takeaways) == len(full_quiz.get("takeaways", []))
            ):
                targeted_review = True
                locked_questions = {
                    question_id: frozen_questions[question_id]
                    for question_id in retained_ids
                }
                review_quiz = {
                    **full_quiz,
                    "questions": [
                        question for question in full_quiz["questions"]
                        if question["questionId"] in target_ids
                    ],
                    "takeaways": [],
                }
        try:
            raw = worker._model_call(
                claim,
                worker.ai.review_grounded,
                state["topic"],
                review_quiz,
                phase="VERIFYING",
            )
        except AIError:
            prior = state["checkpoint"].get("priorReviewResult")
            if prior is not None:
                fallback = {
                    **state,
                    "passed_questions": prior.get("passedQuestions", []),
                    "passed_takeaways": prior.get("passedTakeaways", []),
                    "review_findings": prior.get("findings", []),
                }
                partial = _finalize_partial_questions(fallback, worker, claim)
                if partial is not None:
                    return partial
            raise
        verdict = evaluate_review(
            state["topic"],
            review_quiz,
            raw,
            known_question_ids=list(question_by_id),
        )
        issues, queries = verdict.issues, search_terms(verdict.queries)
        if targeted_review:
            reviewed_questions = {
                **locked_questions,
                **{question["questionId"]: question for question in verdict.passed_questions},
            }
            passed_questions = [
                reviewed_questions[question_id]
                for question_id in question_by_id
                if question_id in reviewed_questions
            ]
            passed_takeaways = frozen_takeaways
            quiz = (
                {
                    **full_quiz,
                    "questions": passed_questions,
                    "takeaways": passed_takeaways,
                }
                if not issues
                and len(passed_questions) == len(full_quiz["questions"])
                and len(passed_takeaways) == len(full_quiz.get("takeaways", []))
                else None
            )
        else:
            passed_questions = verdict.passed_questions
            passed_takeaways = verdict.passed_takeaways
            quiz = verdict.quiz
        review_findings = verdict.findings
        if verdict.findings:
            worker._append_review_diagnostics(claim, verdict.findings)
        issue_codes = set()
        for issue in issues:
            if "不能仅因资料未提及" in issue:
                issue_codes.add("absence_based_exclusion")
            elif "依据不足" in issue:
                issue_codes.add("unknown_option")
            elif "缺少有效的原文引用" in issue:
                issue_codes.add("citation_missing")
            elif "答案不一致" in issue:
                issue_codes.add("answer_mismatch")
            elif "歧义" in issue:
                issue_codes.add("ambiguous_question")
            elif "值得掌握" in issue:
                issue_codes.add("low_learning_value")
            elif "重复" in issue:
                issue_codes.add("duplicate_question")
            else:
                issue_codes.add("other")
        logger.info(
            "Quiz review task=%s passed=%s reviewed_questions=%d frozen_questions=%d "
            "issue_count=%d issue_codes=%s query_count=%d",
            claim.row_id,
            quiz is not None,
            len(review_quiz["questions"]),
            len(locked_questions),
            len(issues),
            sorted(issue_codes),
            len(queries),
        )
        review_result = {
            "issues": issues,
            "queries": queries,
            "passedQuestions": passed_questions,
            "passedTakeaways": passed_takeaways,
            "findings": review_findings,
        }
        current_snapshots = {
            question["questionId"]: question
            for question in full_quiz["questions"]
            if question["questionId"] in {item["questionId"] for item in passed_questions}
        }
        worker._update_checkpoint(
            claim,
            frozenReview={
                "passedQuestions": passed_questions,
                "passedTakeaways": passed_takeaways,
                "questionSnapshots": current_snapshots,
            },
            reviewTargets=None,
        )
        worker._update_checkpoint(
            claim,
            reviewResult=review_result,
            priorReviewResult=None,
            approvedQuiz=quiz,
        )
        review_checkpoint = {
            **state["checkpoint"],
            "frozenReview": {
                "passedQuestions": passed_questions,
                "passedTakeaways": passed_takeaways,
                "questionSnapshots": current_snapshots,
            },
            "reviewTargets": None,
            "reviewResult": review_result,
            "priorReviewResult": None,
            "approvedQuiz": quiz,
        }
    else:
        issues, queries, quiz = previous["issues"], previous["queries"], None
        passed_questions = previous.get("passedQuestions", [])
        passed_takeaways = previous.get("passedTakeaways", [])
        review_findings = previous.get("findings", [])
    if quiz is not None:
        return {"quiz": quiz, "issues": []}
    updates = {
        "passed_questions": passed_questions,
        "passed_takeaways": passed_takeaways,
        "review_findings": review_findings,
    }
    if (
        queries
        and state["supplement_mode"] is None
        and not state["repair_started"]
        and _remaining_budget(runtime.context) >= 3
    ):
        worker._update_checkpoint(claim, priorReviewResult=review_result)
        return {
            **_new_supplement(runtime, "review", queries),
            **updates,
            "issues": issues,
            "checkpoint": {
                **review_checkpoint,
                "priorReviewResult": review_result,
                "supplementPurpose": "review",
                "supplementQueries": queries,
            },
        }
    return {**updates, "issues": issues, "checkpoint": review_checkpoint}


def after_review(state: GenerationState) -> str:
    if state["supplement_mode"] == "review" and not state["supplement_done"]:
        return "retrieve_more_evidence"
    return "repair_candidate" if state["issues"] else "finalize_quiz"


def _finalize_partial_questions(
    state: GenerationState, worker: "Worker", claim: "_Claim"
) -> dict | None:
    passed_questions = state.get("passed_questions", [])
    passed_takeaways = state.get("passed_takeaways", [])
    has_quiz_level_finding = any(
        finding.get("questionId") is None for finding in state.get("review_findings", [])
    )
    if len(passed_questions) < 6 or not passed_takeaways or has_quiz_level_finding:
        return None
    candidate = state.get("candidate") or state.get("quiz")
    if candidate is None:
        return None
    partial = {
        "title": candidate["title"],
        "questions": passed_questions,
        "takeaways": passed_takeaways,
    }
    quiz, _ = worker._validate_structure(state["topic"], partial, allow_partial=True)
    if quiz is None:
        return None
    worker._update_checkpoint(
        claim,
        candidate=quiz,
        corrected=True,
        partialFinalized=True,
        reviewResult=None,
        approvedQuiz=None,
    )
    return {"candidate": quiz, "quiz": quiz, "issues": [], "partial_finalized": True}


def repair_candidate(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    repair_passes = state.get("repair_passes", 0)
    if repair_passes >= 2:
        partial = _finalize_partial_questions(state, worker, claim)
        if partial is not None:
            return partial
        raise AIError(
            "GENERATION_QUALITY_FAILED", _quality_failure_message(state["issues"]), True
        )
    finding_ids = {
        finding.get("questionId")
        for finding in state.get("review_findings", [])
        if isinstance(finding, dict) and isinstance(finding.get("questionId"), str)
    }
    has_quiz_level_finding = any(
        isinstance(finding, dict) and finding.get("questionId") is None
        for finding in state.get("review_findings", [])
    )
    review_targets = sorted(finding_ids) if finding_ids and not has_quiz_level_finding else None
    worker._update_checkpoint(claim, reviewTargets=review_targets)
    try:
        raw = worker._model_call(
            claim,
            worker.ai.repair_grounded,
            state["topic"],
            state["quiz"] if state["quiz"] is not None else state["candidate"],
            state["issues"],
            slots_needed=2,
            repair=True,
            operation_kwargs={"preserve_unaffected": True},
        )
    except AIError as error:
        partial = _finalize_partial_questions(state, worker, claim)
        if partial is not None:
            return partial
        raise
    worker._save_candidate(claim, raw, corrected=True)
    next_repair_pass = repair_passes + 1
    worker._update_checkpoint(
        claim,
        repairPasses=next_repair_pass,
        reviewResult=None,
        partialFinalized=False,
    )
    return {
        "candidate": raw,
        "repair_started": True,
        "repair_passes": next_repair_pass,
        "review_targets": review_targets,
        "checkpoint": {
            **state["checkpoint"],
            "candidate": raw,
            "repairPasses": next_repair_pass,
            "reviewTargets": review_targets,
            "reviewResult": None,
            "partialFinalized": False,
        },
    }


def cited_evidence(topic: dict, quiz: dict) -> list[dict]:
    cited_ids = {
        evidence_id
        for item in [*quiz["takeaways"], *quiz["questions"]]
        for evidence_id in item["evidenceIds"]
    }
    return [item for item in topic["evidence"] if item["evidenceId"] in cited_ids]


def finalize_quiz(state: GenerationState) -> GenerationOutput:
    assert state["quiz"] is not None
    return {
        "topic": state["topic"],
        "quiz": state["quiz"],
        "evidence": cited_evidence(state["topic"], state["quiz"]),
    }


def build_graph():
    graph = StateGraph(
        GenerationState,
        context_schema=GenerationContext,
        input_schema=GenerationInput,
        output_schema=GenerationOutput,
    )
    for node in (
        prepare_input,
        load_saved_evidence,
        resolve_topic,
        search_sources,
        assess_evidence,
        retrieve_more_evidence,
        generate_candidate,
        validate_structure,
        review_candidate,
        repair_candidate,
        finalize_quiz,
    ):
        graph.add_node(node)
    graph.add_edge(START, "prepare_input")
    graph.add_conditional_edges(
        "prepare_input", input_route, ["load_saved_evidence", "resolve_topic", "finalize_quiz"]
    )
    graph.add_edge("resolve_topic", "search_sources")
    graph.add_edge("search_sources", "assess_evidence")
    graph.add_edge("load_saved_evidence", "assess_evidence")
    graph.add_conditional_edges(
        "assess_evidence",
        after_evidence,
        ["validate_structure", "generate_candidate", "retrieve_more_evidence"],
    )
    graph.add_conditional_edges(
        "retrieve_more_evidence",
        after_supplement,
        ["assess_evidence", "validate_structure"],
    )
    graph.add_edge("generate_candidate", "validate_structure")
    graph.add_conditional_edges(
        "validate_structure",
        after_structure,
        ["review_candidate", "repair_candidate", "finalize_quiz"],
    )
    graph.add_conditional_edges(
        "review_candidate",
        after_review,
        ["repair_candidate", "finalize_quiz", "retrieve_more_evidence"],
    )
    graph.add_edge("repair_candidate", "validate_structure")
    graph.add_edge("finalize_quiz", END)
    return graph.compile()


GENERATION_GRAPH = build_graph()
