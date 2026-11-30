import json
from copy import deepcopy

import httpx
import pytest

from app.domain.quizzes import validate_quiz
from app.worker.search import TavilySearch
from scripts import quiz_quality_eval as evaluation
from tests.topic_fixtures import get_topic_version, load_fixed_quiz

ACCEPTANCE = evaluation.read_fixture("acceptance.json")
WUSONG = evaluation.read_fixture("wusong-regressions.json")


def test_recorded_baseline_matches_deterministic_replay():
    assert evaluation.baseline() == evaluation.read_fixture("baseline-v2.json")


@pytest.mark.parametrize("case", ACCEPTANCE + WUSONG, ids=lambda case: case["id"])
def test_frozen_question_can_be_replayed_against_v2_structure(case):
    result = evaluation.audit_question(case)
    expected_gap = case["id"] == "wusong-q05-display-and-explanation"
    assert result["v2StructureAccepted"] == (not expected_gap)
    assert result["expectedPublish"] == case["expected"]["publish"]
    rows = case["judgments"]["options"]
    assert {row["optionId"]: row["status"] for row in rows} == case["expected"]["optionStatuses"]
    assert [row["optionId"] for row in rows] == [
        row["optionId"] for row in case["question"]["options"]
    ]
    evidence = {item["evidenceId"]: item["text"] for item in case["topic"]["evidence"]}
    for row in rows:
        assert row["reason"]
        assert row["status"] == "unknown" or row["citations"]
        for citation in row["citations"]:
            assert citation["quote"] in evidence[citation["evidenceId"]]


def test_wusong_subjective_filter_disagrees_with_the_same_question_evidence():
    case = WUSONG[0]
    assert case["question"]["questionId"] == "q02"
    assert case["question"]["correctOptionIds"] == ["A", "C", "D"]
    assert case["expected"]["lowValue"] and case["expected"]["ambiguous"]
    assert case["judgments"]["options"][1]["citations"] == [
        {"evidenceId": "web-04", "quote": "宋江不舍，与武松结义为兄弟。"}
    ]


def test_wusong_unmarked_answer_and_unknown_option_are_distinct():
    case = WUSONG[1]
    assert case["question"]["questionId"] == "q09"
    assert case["question"]["correctOptionIds"] == ["A", "B"]
    assert case["expected"]["optionStatuses"] == {
        "A": "supported",
        "B": "supported",
        "C": "supported",
        "D": "unknown",
    }
    assert case["question"]["evidenceIds"] == ["web-01"]


def test_wusong_original_display_order_and_explanation_citations():
    case = WUSONG[2]
    question = case["question"]
    assert question["questionId"] == "q05"
    displayed = dict(zip((row["optionId"] for row in question["options"]), "ABC", strict=True))
    assert [displayed[option_id] for option_id in question["correctOptionIds"]] == ["A", "C"]
    assert "B 项" in question["explanation"]
    assert "web-07" in question["explanation"] and "web-07" not in question["evidenceIds"]


def test_fixed_v2_replay_applies_structure_before_review_and_repairs_once():
    topic = {**get_topic_version("seasons", "v1"), "scope": "理解四季成因"}
    correct = validate_quiz(
        evaluation.strict_reference_quiz(), topic, strict_options=True
    ).model_dump(mode="json")
    malformed = deepcopy(correct)
    malformed["questions"][0]["options"][1]["optionId"] = "Z"
    calls = []

    class Replay:
        def generate(self, evidence):
            assert evidence == topic
            calls.append("generate")
            return malformed

        def repair(self, evidence, quiz, issues):
            assert evidence == topic and quiz == malformed
            assert issues and "A, B, C and D" in issues[0]
            calls.append("repair")
            return correct

        def review(self, evidence, quiz):
            assert evidence == topic and quiz == correct
            calls.append("review")
            return {"accepted": True, "issues": []}

    result = evaluation.run_fixed_v2(Replay(), topic)
    assert result["published"] and result["quiz"] == correct
    assert calls == ["generate", "repair", "review"]


def test_model_matrix_has_three_repeatable_interleaved_arms():
    arms = evaluation.MATRIX_ARMS
    assert len(arms) == 3
    assert set(arms["baseline_qwen_flash"].values()) == {"qwen-flash"}
    assert set(arms["qwen37_flash_all"].values()) == {"qwen3.7-flash-2026-07-15"}
    assert arms["qwen_plus_generation_repair"]["generation"] == "qwen-plus-2025-12-01"
    assert arms["qwen_plus_generation_repair"]["repair"] == "qwen-plus-2025-12-01"
    first = evaluation.matrix_schedule(["a", "b", "c"], 12)
    assert first == evaluation.matrix_schedule(["a", "b", "c"], 12)
    assert set(first) == {(case, arm) for case in "abc" for arm in arms}
    assert first != evaluation.matrix_schedule(["a", "b", "c"], 13)
    screened = ["baseline_qwen_flash", "qwen37_flash_all"]
    assert set(evaluation.matrix_schedule(["x", "y"], 12, screened)) == {
        (case, arm) for case in "xy" for arm in screened
    }


def test_failed_matrix_call_retains_model_identity_for_cost_attribution():
    class Client:
        model = "qwen3.7-flash-2026-07-15"

        def review_grounded(self, *_args):
            raise ValueError("invalid response")

    calls = [
        {
            "input_tokens": 20,
            "cached_input_tokens": 0,
            "output_tokens": 4,
        }
    ]
    proxy = evaluation.StageRoutedProxy(
        {Client.model: Client()},
        "qwen37_flash_all",
        calls,
        evaluation.MATRIX_ARMS,
    )
    with pytest.raises(ValueError, match="invalid response"):
        proxy.review_grounded({"evidence": []}, {})
    assert calls[-1]["status"] == "failed"
    assert calls[-1]["stage"] == "review"
    assert calls[-1]["provider"] == "qwen"
    assert calls[-1]["model"] == Client.model


def test_heldout_manifest_has_distinct_public_queries_and_stratified_coverage():
    cases = evaluation.read_fixture("retrieval-cases.json")
    tune = [row for row in cases if row["split"] == "tuning"]
    heldout = [row for row in cases if row["split"] == "heldout"]
    assert len(heldout) == 30 and len(tune) == 10
    assert len({row["id"] for row in cases}) == len(cases)
    assert len({q for row in cases for q in row["queries"]}) == 2 * len(cases)
    for split in (tune, heldout):
        assert {row["domain"] for row in split} == {
            "technology",
            "science",
            "history",
            "life",
            "literature",
        }
    assert {row["scenario"] for row in heldout} == {
        "common",
        "version",
        "fresh",
        "sparse",
        "reprint",
    }


def test_blind_pair_rejects_changed_evidence_and_omits_model_identity():
    quiz = load_fixed_quiz()
    a = {"caseId": "seasons", "evidenceHash": "abc", "published": True, "quiz": quiz}
    b = {**a, "evidenceHash": "xyz"}
    with pytest.raises(ValueError, match="same evidence"):
        evaluation.make_blind_review([a], [b], seed=5)
    blind, key = evaluation.make_blind_review([a], [a], seed=5)
    assert len(blind) == 2 and "version" not in blind[0] and "arm" not in blind[0]
    assert {row["arm"] for row in key} == {"A", "B"}
    assert {row["blindId"] for row in blind} == {row["blindId"] for row in key}


def test_metrics_include_failures_and_keep_evidence_and_coverage_denominators():
    cases = [{"id": "x", "corePointIds": ["p1", "p2"], "keySourceIds": ["s"]}]
    rows = [
        {
            "caseId": "x",
            "passages": [
                {"usable": True, "corePointIds": ["p1"], "keySourceIds": ["s"], "duplicate": False},
                {"usable": False, "corePointIds": [], "keySourceIds": [], "duplicate": True},
            ],
            "partialFailure": True,
            "recovered": True,
            "latencyMs": 20,
            "credits": 3,
        }
    ]
    assert evaluation.retrieval_metrics(cases, rows) == {
        "requests": 1,
        "usableEvidenceRate": 0.5,
        "corePointCoverage": 0.5,
        "keySourceHitRate": 1,
        "duplicateRate": 0.5,
        "partialFailureRecoveryRate": 1,
        "p95LatencyMs": 20,
        "credits": 3,
    }
    runs = [
        {
            "eligible": True,
            "published": True,
            "quiz": load_fixed_quiz(),
            "annotations": {
                "questions": [
                    {"questionId": row["questionId"], "issues": ["low_value"] if i == 0 else []}
                    for i, row in enumerate(load_fixed_quiz()["questions"])
                ],
                "takeawaysOk": True,
            },
            "latencyMs": 20,
            "cost": 2,
        },
        {"eligible": True, "published": False, "quiz": None, "latencyMs": 40, "cost": 4},
    ]
    result = evaluation.quiz_metrics(runs)
    assert result["qualifiedGroupRate"] == 0
    assert result["lowValueQuestionRate"] == pytest.approx(1 / 12)
    assert result["leakedGroupRate"] == 1
    assert result["p95LatencyMs"] == 40
    assert result["costPerQualifiedGroup"] is None


def test_search_ablation_retains_successful_query_and_records_real_request_shape():
    case = {
        "id": "x",
        "scenario": "common",
        "queries": ["first", "second"],
    }
    evidence = "A sufficiently long test excerpt from a source that supports the first query."

    def respond(request):
        payload = json.loads(request.content)
        assert payload["include_usage"]
        if payload["query"] == "second":
            return httpx.Response(429, json={"error": "rate limit"})
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.org/excerpt",
                        "title": "Test evidence",
                        "score": 0.9,
                        "content": evidence,
                        "raw_content": evidence,
                    }
                ],
                "usage": {"credits": 1},
            },
        )

    observed = evaluation.ObservedSearch(httpx.MockTransport(respond))
    search = TavilySearch("fake-no-network", 1, observed)
    strategies = evaluation.index_rows(evaluation.read_fixture("retrieval-strategies.json"), "id")
    legacy = evaluation.capture_retrieval_case(case, strategies["legacy"], search, observed)
    tiered = evaluation.capture_retrieval_case(case, strategies["tiered"], search, observed)
    assert [row["text"] for row in legacy["passages"]] == [evidence]
    assert not legacy["partialFailure"]
    assert [row["text"] for row in tiered["passages"]] == [evidence]
    assert tiered["partialFailure"] and tiered["recovered"] is None and tiered["credits"] is None
    assert [row["status"] for row in tiered["requests"]] == [200, 429]
    assert [row["credits"] for row in tiered["requests"]] == [1, None]
    assert all(row["payload"]["search_depth"] == "advanced" for row in legacy["requests"])
    assert all(row["payload"]["search_depth"] == "basic" for row in tiered["requests"])
    assert all("max_age_hours" not in row["payload"] for row in tiered["requests"])
