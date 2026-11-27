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
from app.worker.retrieval import TopicPlan, applicable_passages, evidence_coverage, search_terms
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
        queries = coverage.queries or plan.queries
        if assessment is None:
            worker._update_checkpoint(
                claim, **{stage: {"passages": passages, "response": response}}
            )
    else:
        queries = plan.queries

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
    covered_urls = {passage["sourceUrl"] for passage in current_passages}
    candidates = (
        [url for url in state.get("urls", []) if url.url not in covered_urls]
        if mode == "coverage" and len(current_passages) < MIN_PASSAGES
        else []
    )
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
    quiz, issues = runtime.context.worker._validate_structure(state["topic"], state["candidate"])
    return {"quiz": quiz, "issues": issues}


def after_structure(state: GenerationState) -> str:
    return "repair_candidate" if state["issues"] else "review_candidate"


def review_candidate(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    assert state["quiz"] is not None
    previous = state["checkpoint"].get("reviewResult")
    if previous is None:
        raw = worker._model_call(
            claim, worker.ai.review_grounded, state["topic"], state["quiz"], phase="VERIFYING"
        )
        verdict = evaluate_review(state["topic"], state["quiz"], raw)
        issues, queries, quiz = verdict.issues, search_terms(verdict.queries), verdict.quiz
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
            "Quiz review task=%s passed=%s issue_count=%d issue_codes=%s query_count=%d",
            claim.row_id,
            quiz is not None,
            len(issues),
            sorted(issue_codes),
            len(queries),
        )
        worker._update_checkpoint(
            claim,
            reviewResult={"issues": issues, "queries": queries},
            approvedQuiz=quiz,
        )
    else:
        issues, queries, quiz = previous["issues"], previous["queries"], None
    if quiz is not None:
        return {"quiz": quiz, "issues": []}
    if (
        queries
        and state["supplement_mode"] is None
        and not state["repair_started"]
        and _remaining_budget(runtime.context) >= 3
    ):
        return {**_new_supplement(runtime, "review", queries), "issues": issues}
    return {"issues": issues}


def after_review(state: GenerationState) -> str:
    if state["supplement_mode"] == "review" and not state["supplement_done"]:
        return "retrieve_more_evidence"
    return "repair_candidate" if state["issues"] else "finalize_quiz"


def repair_candidate(state: GenerationState, runtime: Runtime[GenerationContext]) -> dict:
    worker, claim = runtime.context.worker, runtime.context.claim
    if state["repair_started"]:
        raise AIError(
            "GENERATION_QUALITY_FAILED", "题组未通过质量校验，请重新生成或更换主题。", True
        )
    raw = worker._model_call(
        claim,
        worker.ai.repair_grounded,
        state["topic"],
        state["quiz"] if state["quiz"] is not None else state["candidate"],
        state["issues"],
        slots_needed=2,
        repair=True,
    )
    worker._save_candidate(claim, raw, corrected=True)
    return {
        "candidate": raw,
        "repair_started": True,
        "checkpoint": {**state["checkpoint"], "reviewResult": None},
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
        "validate_structure", after_structure, ["review_candidate", "repair_candidate"]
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
