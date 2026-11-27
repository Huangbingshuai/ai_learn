from copy import deepcopy
from datetime import timedelta

import pytest

from app import db
from app.worker import queue
from tests.test_worker import FakeAI, queue_generation
from tests.topic_fixtures import get_topic_version


@pytest.fixture(autouse=True)
def compare_legacy_rules_in_graph(monkeypatch):
    from app.worker.queue import Worker

    run_original = Worker._generate_graph

    def run_baseline(self, *args):
        return run_original(self, *args, grounded=False)

    monkeypatch.setattr(Worker, "_generate_graph", run_baseline)


@pytest.mark.parametrize("source", ["question", "saved_topic", "refresh_saved"])
def test_graph_joins_current_input_routes(database, settings, source):
    from app.domain.quizzes import GRAPH_RULES_VERSION
    from app.worker.workflow import GENERATION_GRAPH
    from tests.topic_fixtures import load_fixed_quiz

    topic = get_topic_version("seasons", "v1")
    topic.update(
        topicKey="live-test",
        title="四季成因",
        originalInput="为什么会有四季",
        scope="理解四季成因",
        version="web-v1",
        evidenceAt=db.utcnow().isoformat(),
    )
    checkpoint = {"inputSource": "question" if source == "question" else "saved_topic"}
    if source == "saved_topic":
        checkpoint["topic"] = topic
    if source == "refresh_saved":
        checkpoint["savedScope"] = topic["scope"]
    job_id = queue_generation(
        database,
        settings,
        checkpoint=checkpoint,
        topic_key=None if source == "question" else topic["topicKey"],
        topic_input=None if source == "saved_topic" else topic["originalInput"],
        topic_title=None if source == "question" else topic["title"],
        rules_version=GRAPH_RULES_VERSION,
    )
    events = []

    class AI(FakeAI):
        def resolve_topic(self, value):
            events.append("resolve")
            assert ("学习范围：" in value) == (source == "refresh_saved")
            return {
                "title": topic["title"],
                "scope": topic["scope"],
                "queries": ["四季 成因"],
                "needsClarification": False,
            }

        def select_sources(self, intent, passages):
            events.append("select")
            return {"evidenceIds": [row["evidenceId"] for row in passages]}

        def generate(self, resolved_topic):
            events.append("generate")
            assert resolved_topic["scope"] == topic["scope"]
            return deepcopy(self.quiz)

        def review(self, resolved_topic, candidate):
            events.append("review")
            return {"accepted": True, "issues": []}

    class Search:
        def passages(self, queries):
            events.append("search")
            return topic["evidence"]

    worker = queue.Worker(settings, database, AI(quiz=load_fixed_quiz()), Search())
    assert {
        "prepare_input",
        "load_saved_evidence",
        "assess_evidence",
    } <= GENERATION_GRAPH.nodes.keys()
    assert worker.process_once()
    assert events == (
        ["generate", "review"]
        if source == "saved_topic"
        else ["resolve", "search", "select", "generate", "review"]
    )
    with database() as session:
        assert session.get(db.GenerationJob, job_id).status == "SUCCEEDED"


def test_graph_resumes_persisted_candidate(database, settings, fixed_data):
    from app.domain.quizzes import GRAPH_RULES_VERSION

    job_id = queue_generation(database, settings, rules_version=GRAPH_RULES_VERSION)
    with database.begin() as session:
        job = session.get(db.GenerationJob, job_id)
        job.checkpoint = {**job.checkpoint, "candidate": fixed_data, "corrected": False}
        job.call_count = 1
        job.next_run_at = db.utcnow() - timedelta(seconds=1)
    ai = FakeAI(quiz=fixed_data)
    assert queue.Worker(settings, database, ai).process_once()
    assert ai.calls == ["review"]
    with database() as session:
        assert session.get(db.GenerationJob, job_id).status == "SUCCEEDED"
