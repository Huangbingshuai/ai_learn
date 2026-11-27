from datetime import date

import pytest

from app.worker.retrieval import TopicPlan, applicable_passages, evidence_coverage, search_options


def plan(**extra):
    return TopicPlan.model_validate(
        {
            "title": "示例主题",
            "scope": "理解原理与使用条件",
            "needsClarification": False,
            "queries": ["示例 原理", "示例 使用条件"],
            "focusAreas": ["核心原理", "使用条件"],
            **extra,
        }
    )


def evidence(ref, *, published=None, host="source.test", text=None):
    return {
        "evidenceId": ref,
        "sourceUrl": f"https://{host}/{ref}",
        "sourceOrganization": host,
        "text": text or f"出处记录了事实 {ref}。",
        "sourcePublishedAt": published,
    }


def test_current_policy_does_not_treat_recent_fetch_as_recent_publication():
    passages = [
        {**evidence("old", published="Mon, 20 Nov 2023 12:00:00 GMT"), "verifiedAt": "2026-11-26"},
        evidence("fresh", published="2026-11-26"),
        evidence("unknown"),
    ]
    intent = plan(freshness="current")
    assert [x["evidenceId"] for x in applicable_passages(intent, passages, date(2026, 11, 26))] == [
        "fresh"
    ]
    assert search_options(intent, supplementary=False)["max_age_hours"] == 24


def test_stable_queries_use_basic_with_no_tavily_cache_age_override():
    assert search_options(plan(), supplementary=False)["depth"] == "basic"
    assert search_options(plan(), supplementary=False)["max_age_hours"] is None
    assert search_options(plan(), supplementary=True)["depth"] == "advanced"


def test_coverage_compares_known_focus_and_does_not_count_reposts():
    source = evidence("p1", host="trusted.test")
    mirror = evidence("p2", host="repost.test", text=source["text"])
    intent = plan()
    assessment = {
        "evidenceIds": ["p1", "p2"],
        "coveredFocus": [0, 1],
        "missingQueries": [],
        "adequate": True,
        "conflict": False,
    }
    assert not evidence_coverage(intent, [source, mirror], assessment).adequate
    independent = evidence("p2", host="other.test")
    assert evidence_coverage(intent, [source, independent], assessment).adequate
    with pytest.raises(ValueError):
        evidence_coverage(intent, [source, independent], {**assessment, "coveredFocus": [2]})
