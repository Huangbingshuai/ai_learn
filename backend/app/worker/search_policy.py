"""Shared, bounded execution policy for Tavily search batches."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from time import monotonic
from typing import TYPE_CHECKING

from app.domain.topics import normalize
from app.worker.search import MAX_PASSAGES, SearchError, SearchResult, SearchURL

if TYPE_CHECKING:
    from app.worker.search import TavilySearch

logger = logging.getLogger(__name__)
MAX_TAVILY_REQUESTS_PER_JOB = 4
MAX_TAVILY_CREDITS_PER_JOB = 8


@dataclass(frozen=True)
class SearchBatchResult:
    """Normalized outcome shared by legacy and graph generation paths."""

    passages: list[dict]
    urls: list[SearchURL]
    error: SearchError | None
    reported_credits: int | None = None
    request_count: int = 0
    successful_extract_urls: int = 0
    reserved_credits: int = 0


def merge_passages(
    *batches: list[dict], keep_first_ids: bool = False, limit: int = MAX_PASSAGES
) -> list[dict]:
    """Merge evidence while preserving approved IDs and removing duplicate claims."""
    seen, merged = set(), []
    reserved = {item["evidenceId"] for item in batches[0]} if keep_first_ids and batches else set()
    next_id = 1
    for batch_index, batch in enumerate(batches):
        for passage in batch:
            identity = normalize(passage["text"])
            if not identity or identity in seen:
                continue
            seen.add(identity)
            if keep_first_ids and batch_index == 0:
                reference = passage["evidenceId"]
            else:
                while f"web-{next_id:02d}" in reserved:
                    next_id += 1
                reference = f"web-{next_id:02d}"
                next_id += 1
            merged.append({**passage, "evidenceId": reference})
            if len(merged) >= limit:
                return merged
    return merged


def _materialize(batch: dict, *, extracting: bool) -> SearchBatchResult:
    by_url: dict[str, SearchURL] = {}
    passages: list[dict] = []
    for result_dict in batch["results"].values():
        result = SearchResult(
            passages=result_dict["passages"],
            urls=[
                source if isinstance(source, SearchURL) else SearchURL(**source)
                for source in result_dict["urls"]
            ],
            credits=result_dict.get("credits"),
            failed_urls=result_dict.get("failed_urls", []),
        )
        for source in result.urls:
            prior = by_url.get(source.url)
            if prior is None or (not prior.published_at and source.published_at):
                by_url[source.url] = source
        passages.extend(result.passages)

    for passage in passages:
        source = by_url.get(passage["sourceUrl"])
        if source and source.published_at and not passage.get("sourcePublishedAt"):
            passage["sourcePublishedAt"] = source.published_at

    error = None
    failures = batch["errors"]
    if failures:
        limit = 2
        eligible_failures = [
            failure
            for key, failure in failures.items()
            if key not in batch["results"]
            and failure.get("retryable", True)
            and batch.get("query_attempts", {}).get(key, 0) < limit
        ]
        candidates = eligible_failures or list(failures.values())
        first = max(candidates, key=lambda failure: failure.get("retry_after") or 0)
        error = SearchError(
            status=first.get("status"),
            retry_after=first.get("retry_after"),
            configured=first.get("failure_kind") != "configuration",
            failure_kind=first.get("failure_kind"),
            code=first.get("code", "SEARCH_UNAVAILABLE"),
            custom_message=first.get("message"),
        )
        error.retryable = error.retryable and bool(eligible_failures)

    credits = [
        result.get("credits")
        for result in batch["results"].values()
        if type(result.get("credits")) is int
    ]
    return SearchBatchResult(
        passages=merge_passages(passages),
        urls=list(by_url.values()),
        error=error,
        reported_credits=sum(credits) if credits else None,
        request_count=batch["attempts"],
        successful_extract_urls=(
            sum(batch.get("success_counts", {}).values()) if extracting else 0
        ),
        reserved_credits=sum(
            reservation.get("credits", 0) for reservation in batch.get("reservations", [])
        ),
    )


def execute_search_batch(
    search: TavilySearch,
    *,
    batch: dict,
    queries: Sequence[str],
    options: dict,
    urls: Sequence[SearchURL] = (),
    persist: Callable[[dict], bool | None] | None = None,
    phase: str = "READING_SOURCES",
    extract_depth: str = "basic",
    task_id: str | int | None = None,
    batch_name: str | None = None,
) -> SearchBatchResult:
    """Run a bounded batch, retaining each result and failure independently."""
    extracting = bool(urls)
    keys = ["extract"] if extracting else list(queries[:2])
    request_limit = MAX_TAVILY_REQUESTS_PER_JOB
    per_key_limit = 2
    batch.setdefault("attempts", 0)
    batch.setdefault("results", {})
    batch.setdefault("errors", {})
    batch.setdefault("reservations", [])
    batch.setdefault("success_counts", {})
    batch.setdefault("query_attempts", {})
    batch["phase"] = phase
    if batch_name is not None:
        batch["name"] = batch_name

    def save() -> bool:
        if persist:
            return persist(batch) is not False
        return True

    def perform(key: str, *, remove_cache_age: bool = False) -> None:
        reservation_kind = "extract" if extracting else "search"
        reservation_credits = (
            (2 if extracting and extract_depth == "advanced" else 1)
            if extracting
            else (2 if options.get("depth") == "advanced" else 1)
        )
        batch["attempts"] += 1
        batch["query_attempts"][key] = batch["query_attempts"].get(key, 0) + 1
        batch["reservations"].append(
            {
                "kind": reservation_kind,
                "key": key,
                "credits": reservation_credits,
                "depth": extract_depth if extracting else options.get("depth", "basic"),
            }
        )
        if not save():
            batch["attempts"] -= 1
            batch["query_attempts"][key] -= 1
            batch["reservations"].pop()
            batch["errors"][key] = {
                "status": None,
                "retry_after": None,
                "retryable": False,
                "failure_kind": "budget",
                "code": "SEARCH_BUDGET_EXCEEDED",
                "message": "本次生成的资料检索预算已用尽。",
            }
            save()
            logger.warning(
                "Search task=%s batch=%s phase=%s request=%s outcome=budget_exceeded",
                task_id,
                batch_name,
                phase,
                reservation_kind,
            )
            return
        started = monotonic()
        try:
            if extracting:
                result = search.extract(
                    [source.url for source in urls], queries[0], depth=extract_depth
                )
                batch["success_counts"][key] = max(0, len(urls) - len(result.failed_urls))
            else:
                params = {**options, "max_age_hours": None} if remove_cache_age else options
                result = search.search_one(key, **params)
            batch["results"][key] = asdict(result)
            batch["errors"].pop(key, None)
            logger.info(
                "Search task=%s batch=%s phase=%s request=%s depth=%s attempt=%d "
                "outcome=success duration_ms=%d credits=%s reserved_credits=%d "
                "result_urls=%d passages=%d success_extract_urls=%d",
                task_id,
                batch_name,
                phase,
                reservation_kind,
                extract_depth if extracting else options.get("depth", "basic"),
                batch["attempts"],
                int((monotonic() - started) * 1000),
                result.credits,
                reservation_credits,
                len(result.urls),
                len(result.passages),
                batch["success_counts"].get(key, 0),
            )
        except SearchError as error:
            batch["errors"][key] = {
                "status": error.status,
                "retry_after": error.retry_after,
                "retryable": error.retryable,
                "failure_kind": error.failure_kind,
            }
            logger.warning(
                "Search task=%s batch=%s phase=%s request=%s attempt=%d outcome=failure "
                "duration_ms=%d status=%s failure_kind=%s retryable=%s retry_after=%s "
                "reserved_credits=%d",
                task_id,
                batch_name,
                phase,
                reservation_kind,
                batch["attempts"],
                int((monotonic() - started) * 1000),
                error.status,
                error.failure_kind,
                error.retryable,
                error.retry_after,
                reservation_credits,
            )
        save()

    for key in keys:
        if batch["attempts"] >= request_limit or key in batch["results"]:
            continue
        previous = batch["errors"].get(key)
        if previous is not None and (
            not previous.get("retryable", False)
            or batch["query_attempts"].get(key, 0) >= per_key_limit
        ):
            continue
        perform(
            key,
            remove_cache_age=bool(
                previous
                and previous.get("status") == 434
                and options.get("max_age_hours") is not None
            ),
        )
        if batch["errors"].get(key, {}).get("status") == 429:
            break
        if batch["errors"].get(key, {}).get("failure_kind") == "budget":
            break

    if (
        not extracting
        and options.get("max_age_hours") is not None
        and batch["attempts"] < request_limit
    ):
        for key in keys:
            if (
                batch["errors"].get(key, {}).get("status") == 434
                and batch["query_attempts"].get(key, 0) < per_key_limit
            ):
                perform(key, remove_cache_age=True)
                break

    return _materialize(batch, extracting=extracting)
