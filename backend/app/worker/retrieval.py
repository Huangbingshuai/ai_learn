"""Scope and evidence policies for the generation workflow."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.quizzes import validate_chinese_prose
from app.domain.topics import normalize

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
CalendarDay = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
CURRENT_HINT = re.compile(
    r"最新|截至|实时|今天(?:的|有|是|会)|\b(?:latest|today|as of)\b", re.IGNORECASE
)
CURRENT_WINDOW = timedelta(days=7)


class TopicPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
    scope: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=240)]
    queries: list[Short] = Field(max_length=2)
    needsClarification: bool
    focusAreas: list[Short] = Field(max_length=6)
    freshness: Literal["stable", "current", "publication_window"] = "stable"
    startDate: CalendarDay | None = None
    endDate: CalendarDay | None = None
    preferredDomains: list[Short] = Field(default_factory=list, max_length=3)
    specialty: bool = False

    @field_validator("scope")
    @classmethod
    def chinese_text_only(cls, value: str) -> str:
        return validate_chinese_prose(value)

    @model_validator(mode="after")
    def check_plan(self):
        if not self.needsClarification and (not self.queries or not self.focusAreas):
            raise ValueError("The search plan requires focused terms and learning facets")
        start = date.fromisoformat(self.startDate) if self.startDate else None
        end = date.fromisoformat(self.endDate) if self.endDate else None
        if start and end and start > end:
            raise ValueError("Publication dates must be chronological")
        if self.freshness == "publication_window" and not (start or end):
            raise ValueError("A publication window requires a date")
        return self


class SourceAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    evidenceIds: list[str] = Field(max_length=16)
    coveredFocus: list[int] = Field(max_length=6)
    missingQueries: list[Short] = Field(max_length=2)
    adequate: bool
    conflict: bool


@dataclass(frozen=True)
class Coverage:
    passages: list[dict]
    adequate: bool
    queries: list[str]


def search_terms(queries: list[str]) -> list[str]:
    """Use short public search hints rather than raw inputs or URLs."""
    return list(
        dict.fromkeys(
            " ".join(query.split())
            for query in queries
            if isinstance(query, str)
            and 2 <= len(query.strip()) <= 120
            and not re.search(r"https?://|\S+@\S+|\b\d{11,}\b|[\r\n]", query, re.IGNORECASE)
        )
    )[:2]


def search_options(plan: TopicPlan, *, supplementary: bool) -> dict:
    return {
        "depth": "advanced" if plan.specialty or supplementary else "basic",
        "max_age_hours": 24 if plan.freshness == "current" else None,
        "start_date": plan.startDate if plan.freshness == "publication_window" else None,
        "end_date": plan.endDate if plan.freshness == "publication_window" else None,
        "preferred_domains": tuple(
            domain.lower()
            for domain in plan.preferredDomains
            if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", domain, re.IGNORECASE)
        ),
    }


def _publication_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        try:
            return parsedate_to_datetime(value).date()
        except (TypeError, ValueError, OverflowError):
            return None


def applicable_passages(plan: TopicPlan, passages: list[dict], today: date) -> list[dict]:
    if plan.freshness == "stable":
        return passages
    if plan.freshness == "current":
        start, end = today - CURRENT_WINDOW, today
    else:
        start = date.fromisoformat(plan.startDate) if plan.startDate else date.min
        end = date.fromisoformat(plan.endDate) if plan.endDate else today
    return [
        item
        for item in passages
        if (published := _publication_date(item.get("sourcePublishedAt")))
        and start <= published <= end
    ]


def evidence_coverage(plan: TopicPlan, passages: list[dict], response: dict) -> Coverage:
    assessment = SourceAssessment.model_validate(response)
    bound = {row["evidenceId"]: row for row in passages}
    ids = set(assessment.evidenceIds)
    focus = set(assessment.coveredFocus)
    if (
        len(ids) != len(assessment.evidenceIds)
        or not ids <= bound.keys()
        or len(focus) != len(assessment.coveredFocus)
        or not focus <= set(range(len(plan.focusAreas)))
    ):
        raise ValueError("Source assessment references unknown evidence or learning facets")
    selected = [row for row in passages if row["evidenceId"] in ids]
    origins, facts = set(), set()
    for row in selected:
        fact = normalize(row["text"])
        if fact not in facts:
            facts.add(fact)
            origins.add(row.get("sourceOrganization") or row["sourceUrl"])
    adequate = (
        assessment.adequate
        and not assessment.conflict
        and len(origins) >= 2
        and len(facts) >= 2
        and len(focus) >= min(2, len(plan.focusAreas))
    )
    return Coverage(selected, adequate, search_terms(assessment.missingQueries))
