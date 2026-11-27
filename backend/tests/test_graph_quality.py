from copy import deepcopy
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db
from app.domain.quizzes import GRAPH_RULES_VERSION
from app.main import create_app
from app.worker.quality import GroundedReview
from app.worker.queue import Worker
from app.worker.search import SearchError, SearchResult, SearchURL
from tests.topic_fixtures import get_topic_version, load_fixed_quiz


def make_candidate():
    quiz = load_fixed_quiz()
    for index, question in enumerate(quiz["questions"], 1):
        question["questionId"] = f"q{index:02d}"
        ids = {}
        for option_index, option in enumerate(question["options"]):
            ids[option["optionId"]] = option["optionId"] = chr(65 + option_index)
        question["correctOptionIds"] = [ids[value] for value in question["correctOptionIds"]]
        if question["type"] == "multi" and len(question["options"]) == 3:
            question["options"].append({"optionId": "D", "text": "所有季节的日照完全相同"})
    return quiz


class GraphModel:
    def __init__(self, *, pending_review=False, freshness="stable"):
        self.calls = []
        self.pending_review = pending_review
        self.freshness = freshness

    def plan_topic(self, raw):
        self.calls.append("plan")
        return {
            "title": "地轴倾斜",
            "scope": "地轴与季节",
            "queries": ["地轴 倾斜", "地轴 日照"],
            "focusAreas": ["地轴倾斜", "日照角度"],
            "freshness": self.freshness,
            "needsClarification": False,
        }

    def assess_sources(self, plan, passages):
        self.calls.append("sources")
        return {
            "evidenceIds": [p["evidenceId"] for p in passages[:6]],
            "coveredFocus": [0, 1],
            "missingQueries": [],
            "adequate": True,
            "conflict": False,
        }

    def generate_grounded(self, topic):
        self.calls.append("generate")
        quiz = deepcopy(make_candidate())
        ref = topic["evidence"][0]["evidenceId"]
        for row in quiz["questions"] + quiz["takeaways"]:
            row["evidenceIds"] = [ref]
        return quiz

    def review_grounded(self, topic, quiz):
        self.calls.append("review")
        source = topic["evidence"][-1]
        citations = [{"evidenceId": source["evidenceId"], "quote": source["text"][:90]}]
        questions = []
        for q in quiz["questions"]:
            options = []
            for option in q["options"]:
                status = "supported" if option["optionId"] in q["correctOptionIds"] else "excluded"
                options.append(
                    {
                        "optionId": option["optionId"],
                        "status": status,
                        "reason": "资料给出了对应的条件。",
                        "citations": citations,
                    }
                )
            questions.append(
                {
                    "questionId": q["questionId"],
                    "learningValue": True,
                    "unambiguous": True,
                    "options": options,
                }
            )
        if self.pending_review:
            questions[0]["options"][-1].update(status="unknown", searchQuery="季节 地轴 新证据")
            self.pending_review = False
        return GroundedReview.model_validate(
            {
                "questions": questions,
                "takeaways": [
                    {"index": i, "citations": citations} for i in range(len(quiz["takeaways"]))
                ],
            }
        )


class GraphSearch:
    def __init__(self, *, mode="normal"):
        self.mode = mode
        self.calls = []
        self.evidence = get_topic_version("seasons", "v1")["evidence"]
        self.evidence[0]["sourceOrganization"] = "机构甲"
        self.evidence[1]["sourceOrganization"] = "机构乙"
        self.urls = [SearchURL(row["sourceUrl"], row["sourceTitle"]) for row in self.evidence[:2]]

    def search_one(self, query, **options):
        self.calls.append((query, options))
        if self.mode == "partial" and query == "地轴 日照":
            raise SearchError(status=429, retry_after=67)
        if (
            self.mode == "resume"
            and query == "地轴 日照"
            and self.calls.count((query, options)) == 1
        ):
            raise SearchError(status=503)
        if self.mode == "retry" and len(self.calls) == 1:
            raise SearchError(status=429, retry_after=67)
        if self.mode == "resume" and query == "地轴 倾斜":
            return SearchResult(self.evidence[:1], self.urls[:1], 1)
        if self.mode == "extract":
            return SearchResult(self.evidence[:1], self.urls, 1)
        if query == "季节 地轴 新证据":
            return SearchResult(self.evidence[2:3], self.urls, 2)
        passages = self.evidence[:2]
        if self.mode == "stale":
            passages = [{**p, "sourcePublishedAt": "2020-01-01"} for p in passages]
        return SearchResult(passages, self.urls, 1)

    def extract(self, urls, query, *, depth="basic"):
        self.calls.append(("extract", urls))
        assert depth == "basic"
        assert urls == [self.urls[1].url]
        return SearchResult(self.evidence[1:2], self.urls[1:], 1)


def enqueue(client, payload, key):
    response = client.post("/v1/dev/auth", json={"deviceId": "quality-device"})
    headers = {"Authorization": f"Bearer {response.json()['accessToken']}"}
    response = client.post(
        "/v1/generation-jobs",
        json=payload,
        headers={**headers, "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.json()
    return response.json()["jobId"], headers


@pytest.mark.parametrize("mode", ["normal", "partial", "extract", "review"])
def test_current_api_routes_publish_only_grounded_quizzes(database, settings, mode):
    settings = settings.model_copy(update={"generation_graph_enabled": True})
    model = GraphModel(pending_review=mode == "review")
    search = GraphSearch(mode=mode)
    worker = Worker(settings, database, model, search)
    with TestClient(create_app(settings, database)) as client:
        job_id, headers = enqueue(client, {"topic": "为何有四季"}, "graph-quality")
        assert worker.process_once()
        with database() as session:
            job = session.get(db.GenerationJob, job_id)
            assert job.rules_version == GRAPH_RULES_VERSION and job.status == "SUCCEEDED", (
                job.status,
                job.error_code,
                search.calls,
                model.calls,
            )
            quiz = session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id))
            assert quiz.content["questions"][0]["explanation"].startswith("A ")
            assert len(quiz.content["questions"]) == 12
            assert job.search_count == (2 if mode in {"extract", "review"} else 1)
            if mode == "normal":
                assert len(search.calls) == 2
                assert all(call[1]["depth"] == "basic" for call in search.calls)
            if mode == "extract":
                assert [call[0] for call in search.calls].count("extract") == 1
            if mode == "review":
                assert model.calls.count("review") == 2 and len(search.calls) == 3
                assert quiz.evidence[0]["evidenceId"] == "web-03"
            topic_key = job.topic_key

        follow_up, _ = enqueue(client, {"topicKey": topic_key}, "reused-quality")
        search.calls.clear()
        model.calls.clear()
        assert worker.process_once()
        assert not search.calls and model.calls == ["generate", "review"]
        reply = client.get(f"/v1/generation-jobs/{follow_up}", headers=headers)
        assert reply.json()["status"] == "SUCCEEDED"


def test_rate_limit_requeues_before_expiry_and_resumes_in_budget(database, settings):
    settings = settings.model_copy(update={"generation_graph_enabled": True})
    model = GraphModel()
    search = GraphSearch(mode="retry")
    worker = Worker(settings, database, model, search)
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "retry-quality")
    assert worker.process_once()
    with database.begin() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "QUEUED"
        assert job.next_run_at > db.utcnow() + timedelta(seconds=55)
        job.next_run_at = db.utcnow()
    assert worker.process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "SUCCEEDED"
        assert job.search_count == 1 and len(search.calls) == 3
    assert model.calls == ["plan", "sources", "generate", "review"]


def test_graph_resume_skips_checkpointed_success_and_retries_only_failed_query(database, settings):
    settings = settings.model_copy(update={"generation_graph_enabled": True})
    model = GraphModel()
    search = GraphSearch(mode="resume")
    worker = Worker(settings, database, model, search)
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "graph-search-resume")

    assert worker.process_once()
    with database.begin() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "QUEUED"
        batch = job.checkpoint["searchBatches"]["initial"]
        assert set(batch["results"]) == {"地轴 倾斜"}
        assert batch["errors"]["地轴 日照"]["status"] == 503
        job.next_run_at = db.utcnow()

    assert worker.process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "SUCCEEDED"
    assert [query for query, _ in search.calls] == ["地轴 倾斜", "地轴 日照", "地轴 日照"]


def test_job_request_budget_stops_search_before_the_next_http_call(database, settings):
    settings = settings.model_copy(
        update={"generation_graph_enabled": True, "max_search_requests_per_job": 1}
    )
    search = GraphSearch()
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "search-request-budget")
    assert Worker(settings, database, GraphModel(), search).process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "SUCCEEDED"
        assert job.checkpoint is None
    assert len(search.calls) == 1


def test_credit_budget_prevents_an_unaffordable_advanced_search(database, settings):
    settings = settings.model_copy(
        update={"generation_graph_enabled": True, "max_search_credits_per_job": 1}
    )

    class SpecialtyModel(GraphModel):
        def plan_topic(self, raw):
            plan = super().plan_topic(raw)
            plan["specialty"] = True
            return plan

    search = GraphSearch()
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "search-credit-budget")
    assert Worker(settings, database, SpecialtyModel(), search).process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "FAILED"
        assert job.error_code == "SEARCH_BUDGET_EXCEEDED"
    assert search.calls == []


def test_active_freshness_cannot_use_stale_evidence(database, settings):
    settings = settings.model_copy(update={"generation_graph_enabled": True})
    model = GraphModel()
    search = GraphSearch(mode="stale")
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "最新的季节变化有哪些"}, "current-quality")
    assert Worker(settings, database, model, search).process_once()
    assert model.calls == ["plan"]
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert job.status == "FAILED" and job.error_code == "SOURCE_INSUFFICIENT"
        assert all(options["max_age_hours"] == 24 for _, options in search.calls)


def test_rejected_after_repair_never_saves_partial_topic(database, settings):
    settings = settings.model_copy(update={"generation_graph_enabled": True})
    search = GraphSearch()

    class Model(GraphModel):
        def review_grounded(self, topic, quiz):
            verdict = super().review_grounded(topic, quiz)
            verdict.questions[0].learningValue = False
            return verdict

        def repair_grounded(self, topic, quiz, issues):
            self.calls.append("repair")
            assert issues[0].startswith("q01 ")
            return quiz

    model = Model()
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "quality-failure")
    assert Worker(settings, database, model, search).process_once()
    with database() as session:
        job = session.get(db.GenerationJob, job_id)
        assert (job.status, job.error_code) == ("FAILED", "GENERATION_QUALITY_FAILED")
        assert job.call_count == 6 and job.repaired
        assert session.scalar(select(db.Quiz).where(db.Quiz.job_id == job_id)) is None
        assert not session.scalars(select(db.SavedTopic)).all()
    assert model.calls == ["plan", "sources", "generate", "review", "repair", "review"]


def test_new_facet_searches_instead_of_extracting_unrelated_candidate(database, settings):
    settings = settings.model_copy(update={"generation_graph_enabled": True})

    class Model(GraphModel):
        def assess_sources(self, plan, passages):
            report = super().assess_sources(plan, passages)
            if self.calls.count("sources") == 1:
                report.update(adequate=False, missingQueries=["地轴 公转 关系"])
            return report

    search = GraphSearch()
    search.urls.append(SearchURL("https://example.com/another-page", "泛读资料"))
    model = Model()
    with TestClient(create_app(settings, database)) as client:
        job_id, _ = enqueue(client, {"topic": "为何有四季"}, "targeted-search")
    assert Worker(settings, database, model, search).process_once()
    with database() as session:
        assert session.get(db.GenerationJob, job_id).status == "SUCCEEDED"
    assert search.calls[-1][0] == "地轴 公转 关系"
    assert search.calls[-1][1]["depth"] == "advanced"
