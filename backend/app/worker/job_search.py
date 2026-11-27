"""Durable external retrieval attempts for LangGraph generation jobs."""

from dataclasses import asdict
from typing import TYPE_CHECKING, Literal

from app.db import GenerationJob, utcnow
from app.worker.retrieval import TopicPlan, search_options, search_terms
from app.worker.search import SearchError, SearchURL
from app.worker.search_policy import (
    MAX_TAVILY_CREDITS_PER_JOB,
    MAX_TAVILY_REQUESTS_PER_JOB,
    SearchBatchResult,
    execute_search_batch,
)

if TYPE_CHECKING:
    from app.worker.queue import Worker, _Claim

BatchName = Literal["initial", "supplement"]


RetrievedBatch = SearchBatchResult


def _read_batch(
    worker: "Worker",
    claim: "_Claim",
    name: BatchName,
    queries: list[str],
    urls: list[SearchURL],
) -> dict:
    with worker.sessions.begin() as session:
        row = worker._owned(session, claim, lock=True)
        assert isinstance(row, GenerationJob)
        checkpoint = row.checkpoint or {}
        batches = checkpoint.get("searchBatches", {})
        if name in batches:
            return batches[name]
        if row.search_count >= 2:
            raise SearchError(configured=False)
        active_queries = search_terms(queries)
        new = {
            "queries": active_queries,
            "urls": [asdict(url) for url in urls[:2]] if active_queries else [],
            "attempts": 0,
            "results": {},
            "errors": {},
        }
        row.search_count += 1
        row.checkpoint = {**checkpoint, "searchBatches": {**batches, name: new}}
        return new


def _store_batch(
    worker: "Worker", claim: "_Claim", name: BatchName, batch: dict, phase: str
) -> bool:
    with worker.sessions.begin() as session:
        row = worker._owned(session, claim, lock=True)
        assert isinstance(row, GenerationJob)
        checkpoint = row.checkpoint or {}
        batches = {**checkpoint.get("searchBatches", {}), name: batch}
        requests, reserved_credits = 0, 0
        for saved in batches.values():
            attempts = int(saved.get("attempts", 0))
            reservations = saved.get("reservations", [])
            requests += max(attempts, len(reservations))
            reserved_credits += sum(int(item.get("credits", 0)) for item in reservations)
            # Old checkpoints predate reservations. Charge them the maximum request cost.
            reserved_credits += max(0, attempts - len(reservations)) * 2
        request_limit = min(
            worker.settings.max_search_requests_per_job, MAX_TAVILY_REQUESTS_PER_JOB
        )
        credit_limit = min(worker.settings.max_search_credits_per_job, MAX_TAVILY_CREDITS_PER_JOB)
        if requests > request_limit or reserved_credits > credit_limit:
            return False
        row.phase = phase
        row.lease_until = min(utcnow() + worker.lease_duration, row.expires_at)
        row.checkpoint = {
            **checkpoint,
            "searchBatches": batches,
            "searchPolicyVersion": 1,
        }
        return True


def retrieve_batch(
    worker: "Worker",
    claim: "_Claim",
    plan: TopicPlan,
    name: BatchName,
    queries: list[str],
    *,
    urls: list[SearchURL] | None = None,
    phase: str = "READING_SOURCES",
) -> RetrievedBatch:
    batch = _read_batch(worker, claim, name, queries, urls or [])
    options = search_options(plan, supplementary=name == "supplement")
    sources = [SearchURL(**source) for source in batch.get("urls", [])]
    return execute_search_batch(
        worker.search,
        batch=batch,
        queries=batch["queries"],
        options=options,
        urls=sources,
        persist=lambda current: _store_batch(worker, claim, name, current, phase),
        phase=f"{phase}:{name}",
        task_id=claim.row_id,
        batch_name=name,
    )
