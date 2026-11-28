from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.db import KnowledgeChunk, KnowledgeDocument, User, utcnow
from app.worker.ai import AIError
from app.worker.rag_workflow import (
    _document_batches,
    _keep_structurally_valid_items,
    fail_generation,
    load_document_chunks,
    plan_document_coverage,
    prepare_whole_document_quiz,
    resolve_study_scope,
    review_candidate,
    route_after_study_scope,
    select_study_scope,
)


@pytest.mark.parametrize("question", ["", "  ", "\n\t"])
def test_empty_question_selects_whole_document_without_classifier(question):
    assert resolve_study_scope(question, None) == "WHOLE_DOCUMENT"


@pytest.mark.parametrize(
    ("classification", "expected"),
    [
        ({"scope": "WHOLE_DOCUMENT", "confidence": 0.9}, "WHOLE_DOCUMENT"),
        ({"scope": "FOCUSED", "confidence": 0.99}, "FOCUSED"),
        ({"scope": "WHOLE_DOCUMENT", "confidence": 0.69}, "FOCUSED"),
        ({"scope": "UNKNOWN", "confidence": 0.99}, "FOCUSED"),
        ({"scope": "WHOLE_DOCUMENT", "confidence": True}, "FOCUSED"),
        (None, "FOCUSED"),
    ],
)
def test_nonempty_question_uses_confident_classifier_or_focused_fallback(classification, expected):
    assert resolve_study_scope("只想学光合作用", classification) == expected


def test_document_batches_cover_tail_without_exceeding_chunk_bound():
    chunks = [{"chunkId": str(index), "text": "x"} for index in range(25)]

    batches = _document_batches(chunks)

    assert [len(batch) for batch in batches] == [12, 12, 1]
    assert [item["chunkId"] for batch in batches for item in batch] == [str(i) for i in range(25)]


def test_rag_candidate_drops_one_invalid_question_and_keeps_valid_peers():
    valid_question = {
        "questionId": "q01",
        "type": "single",
        "stem": "植物通过什么过程制造养分？",
        "options": [
            {"optionId": "A", "text": "光合作用"},
            {"optionId": "B", "text": "呼吸作用"},
        ],
        "correctOptionIds": ["A"],
        "explanation": "资料说明植物通过光合作用制造养分。",
        "evidenceIds": ["d_chunk-1"],
    }
    invalid_question = {
        **valid_question,
        "questionId": "q02",
        "stem": "植物主要通过什么过程制造养分？",
        "correctOptionIds": ["missing-option"],
    }
    raw = {
        "title": "植物基础",
        "questions": [valid_question, invalid_question],
        "takeaways": [{"text": "植物通过光合作用制造养分。", "evidenceIds": ["d_chunk-1"]}],
    }

    filtered = _keep_structurally_valid_items({"evidence": [{"evidenceId": "d_chunk-1"}]}, raw)

    assert [question["questionId"] for question in filtered["questions"]] == ["q01"]
    assert filtered["takeaways"] == raw["takeaways"]


def test_rag_review_keeps_reviewed_question_when_a_peer_review_is_missing():
    from app.domain.quizzes import validate_quiz

    topic = {
        "evidence": [
            {
                "evidenceId": "d_chunk-1",
                "text": "植物通过光合作用制造养分。呼吸作用释放能量。",
            }
        ]
    }
    question = {
        "questionId": "q01",
        "type": "single",
        "stem": "植物通过什么过程制造养分？",
        "options": [
            {"optionId": "A", "text": "光合作用"},
            {"optionId": "B", "text": "呼吸作用"},
        ],
        "correctOptionIds": ["A"],
        "explanation": "资料说明植物通过光合作用制造养分。",
        "evidenceIds": ["d_chunk-1"],
    }
    missing_peer = {**question, "questionId": "q02", "stem": "植物通过什么过程制造养分？"}
    quiz = {
        "title": "植物基础",
        "questions": [question, missing_peer],
        "takeaways": [{"text": "植物通过光合作用制造养分。", "evidenceIds": ["d_chunk-1"]}],
    }
    citation = [{"evidenceId": "d_chunk-1", "quote": "植物通过光合作用制造养分。"}]
    verdict = {
        "questions": [
            {
                "questionId": "q01",
                "learningValue": True,
                "unambiguous": True,
                "options": [
                    {
                        "optionId": "A",
                        "status": "supported",
                        "reason": "原文直接说明。",
                        "citations": citation,
                    },
                    {
                        "optionId": "B",
                        "status": "excluded",
                        "reason": "原文说明其作用不同。",
                        "citations": citation,
                    },
                ],
            }
        ],
        "takeaways": [{"index": 0, "citations": citation}],
        "coverageIssue": None,
    }

    class ReviewWorker:
        ai = SimpleNamespace(review_grounded=lambda *_args: None)

        def _model_call(self, *_args, **_kwargs):
            return verdict

        def _validate_structure(self, topic_arg, raw, **kwargs):
            try:
                validated = validate_quiz(raw, topic_arg, **kwargs)
            except ValueError as error:
                return None, [str(error)]
            return validated.model_dump(mode="json", by_alias=True), []

    result = review_candidate(
        {"topic": topic, "quiz": quiz},
        SimpleNamespace(context=SimpleNamespace(worker=ReviewWorker(), claim=object())),
    )

    assert [item["questionId"] for item in result["quiz"]["questions"]] == ["q01"]
    assert result["issues"] == []


class ScopeWorker:
    def __init__(self, classification):
        self.classification = classification
        self.calls = []
        self.checkpoint_updates = []
        self.ai = SimpleNamespace(classify_rag_study_scope=lambda question: question)

    def _model_call(self, claim, operation, question, **kwargs):
        self.calls.append((operation.__name__, question, kwargs))
        return self.classification

    def _update_checkpoint(self, claim, **values):
        self.checkpoint_updates.append(values)


@pytest.mark.parametrize(
    ("question", "classification", "expected", "expected_calls"),
    [
        ("", None, "WHOLE_DOCUMENT", 0),
        ("  ", None, "WHOLE_DOCUMENT", 0),
        ("系统学习整份资料", {"scope": "WHOLE_DOCUMENT", "confidence": 0.9}, "WHOLE_DOCUMENT", 1),
        ("只学第三章", {"scope": "WHOLE_DOCUMENT", "confidence": 0.4}, "FOCUSED", 1),
    ],
)
def test_scope_node_persists_automatic_decision(question, classification, expected, expected_calls):
    worker = ScopeWorker(classification)
    runtime = SimpleNamespace(context=SimpleNamespace(worker=worker, claim=object()))
    state = {"question": question, "checkpoint": {}}

    result = select_study_scope(state, runtime)

    assert result["study_scope"] == expected
    assert len(worker.calls) == expected_calls
    assert worker.checkpoint_updates[-1]["ragStudyScope"] == expected
    assert route_after_study_scope(result) == (
        "whole_document" if expected == "WHOLE_DOCUMENT" else "focused"
    )


def test_scope_node_reuses_persisted_decision_without_reclassification():
    worker = ScopeWorker({"scope": "WHOLE_DOCUMENT", "confidence": 0.99})
    runtime = SimpleNamespace(context=SimpleNamespace(worker=worker, claim=object()))

    result = select_study_scope(
        {"question": "针对某个范围", "checkpoint": {"ragStudyScope": "WHOLE_DOCUMENT"}},
        runtime,
    )

    assert result["study_scope"] == "WHOLE_DOCUMENT"
    assert worker.calls == []
    assert worker.checkpoint_updates == []


class CoverageWorker:
    def __init__(self, *, fail_on_call=None):
        self.settings = SimpleNamespace(document_context_max_chars=24000)
        self.ai = SimpleNamespace(plan_rag_document_batch=lambda *_args: {})
        self.calls = []
        self.checkpoint = {}
        self.fail_on_call = fail_on_call
        self.result_factory = lambda chunks: {
            "supportedPoints": [{"point": "共同考点", "evidenceIds": [chunks[0]["evidenceId"]]}]
        }

    def _model_call(self, _claim, _operation, chunks, _intent, **_kwargs):
        self.calls.append(chunks)
        if self.fail_on_call == len(self.calls):
            raise AIError("PROVIDER_TIMEOUT", "retry", True)
        return self.result_factory(chunks)

    def _update_checkpoint(self, _claim, **values):
        self.checkpoint.update(values)


def _coverage_runtime(worker):
    return SimpleNamespace(context=SimpleNamespace(worker=worker, claim=object()))


def test_document_coverage_plans_every_batch_deduplicates_and_keeps_provenance():
    worker = CoverageWorker()
    chunks = [
        {
            "chunkId": f"chunk-{index}",
            "chunkIndex": index,
            "location": f"第 {index + 1} 页",
            "text": "正文",
        }
        for index in range(25)
    ]

    result = plan_document_coverage(
        {"document_chunks": chunks, "checkpoint": {}, "question": "系统学习"},
        _coverage_runtime(worker),
    )

    assert [len(call) for call in worker.calls] == [12, 12, 1]
    assert result["document_planned_points"] == [
        {"point": "共同考点", "evidenceIds": ["d_chunk-0", "d_chunk-12", "d_chunk-24"]}
    ]
    assert worker.checkpoint["ragCoverageProgress"] == {"completedBatches": 3, "totalBatches": 3}


def test_document_coverage_resumes_completed_batches_after_later_batch_failure():
    chunks = [
        {"chunkId": f"chunk-{index}", "chunkIndex": index, "location": None, "text": "正文"}
        for index in range(25)
    ]
    worker = CoverageWorker(fail_on_call=2)
    state = {"document_chunks": chunks, "checkpoint": {}, "question": ""}

    with pytest.raises(AIError):
        plan_document_coverage(state, _coverage_runtime(worker))

    saved_plans = worker.checkpoint["ragDocumentPlans"]
    assert worker.checkpoint["ragCoverageProgress"] == {"completedBatches": 1, "totalBatches": 3}
    worker.fail_on_call = None
    worker.calls = []

    result = plan_document_coverage(
        {**state, "checkpoint": worker.checkpoint}, _coverage_runtime(worker)
    )

    assert [len(call) for call in worker.calls] == [12, 1]
    assert result["document_planned_points"]
    assert len(worker.checkpoint["ragDocumentPlans"]) == len(saved_plans) + 2


def test_document_coverage_selects_distinct_points_across_late_chapters():
    worker = CoverageWorker()

    def eight_points(chunks):
        return {
            "supportedPoints": [
                {
                    "point": f"第 {chunk['chunkIndex'] + 1} 个考点",
                    "evidenceIds": [chunk["evidenceId"]],
                }
                for chunk in chunks[:8]
            ]
        }

    worker.result_factory = eight_points
    chunks = [
        {
            "chunkId": f"chunk-{index}",
            "chunkIndex": index,
            "location": f"章节 {index // 12 + 1}",
            "text": "正文",
        }
        for index in range(48)
    ]

    result = plan_document_coverage(
        {"document_chunks": chunks, "checkpoint": {}, "question": "系统学习"},
        _coverage_runtime(worker),
    )

    points = result["document_planned_points"]
    cited_chunk_indexes = [
        int(point["evidenceIds"][0].removeprefix("d_chunk-")) for point in points
    ]
    assert len(points) == 24
    assert len({point["point"] for point in points}) == 24
    assert min(cited_chunk_indexes) < 12
    assert max(cited_chunk_indexes) >= 36
    assert worker.checkpoint["ragCoverageProgress"] == {"completedBatches": 4, "totalBatches": 4}


def test_document_without_supported_learning_points_fails_without_padding():
    worker = CoverageWorker()
    worker.result_factory = lambda _chunks: {"supportedPoints": []}
    chunks = [{"chunkId": "chunk-0", "chunkIndex": 0, "location": None, "text": "无可用正文"}]

    with pytest.raises(AIError, match="没有足够清晰") as failure:
        plan_document_coverage(
            {"document_chunks": chunks, "checkpoint": {}, "question": ""},
            _coverage_runtime(worker),
        )

    assert failure.value.code == "RAG_EVIDENCE_INSUFFICIENT"


def test_whole_document_review_failure_explains_that_nothing_passed_verification():
    with pytest.raises(AIError, match="没有题目通过资料核验") as failure:
        fail_generation({"study_scope": "WHOLE_DOCUMENT", "issues": ["题目依据不足"]})

    assert failure.value.code == "RAG_EVIDENCE_INSUFFICIENT"


def test_whole_document_quiz_evidence_keeps_original_locations_and_is_bounded():
    worker = CoverageWorker()
    chunks = [
        {
            "chunkId": f"chunk-{index}",
            "documentName": "课程资料.pdf",
            "chunkIndex": index,
            "location": f"第 {index + 1} 页",
            "text": "知识内容" * 500,
        }
        for index in range(24)
    ]
    points = [
        {"point": f"考点 {index}", "evidenceIds": [f"d_chunk-{index}"]} for index in range(24)
    ]

    result = prepare_whole_document_quiz(
        {
            "document_chunks": chunks,
            "document_planned_points": points,
            "document_name": "课程资料.pdf",
            "question": "",
        },
        _coverage_runtime(worker),
    )

    assert len(result["evidence"]) == 24
    assert result["candidate"]["questionCount"] == 24
    assert sum(len(item["text"]) for item in result["evidence"]) <= 24000
    assert [item["chunkIndex"] for item in result["evidence"]] == list(range(24))
    assert result["evidence"][0]["location"] == "第 1 页"


def _insert_document(database, user_id, *, status="READY", filename="资料.txt"):
    now = utcnow()
    with database.begin() as session:
        document = KnowledgeDocument(
            user_id=user_id,
            filename=filename,
            media_type="text/plain",
            size_bytes=50,
            storage_key=f"test/{uuid4().hex}.txt",
            status=status,
            extracted_text="提取正文",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        return document.id


def test_full_document_loader_returns_all_owner_chunks_in_order(database):
    now = utcnow()
    with database.begin() as session:
        owner = User(app_id="test-wechat", openid=uuid4().hex)
        other = User(app_id="test-wechat", openid=uuid4().hex)
        session.add_all([owner, other])
        session.flush()
        document = KnowledgeDocument(
            user_id=owner.id,
            filename="植物生态.txt",
            media_type="text/plain",
            size_bytes=100,
            storage_key=f"test/{uuid4().hex}.txt",
            status="READY",
            extracted_text="正文",
            created_at=now,
            updated_at=now,
        )
        session.add(document)
        session.flush()
        session.add_all(
            [
                KnowledgeChunk(
                    user_id=owner.id,
                    document_id=document.id,
                    chunk_index=2,
                    content="第三段正文",
                    location="第 3 页",
                    embedding=None,
                ),
                KnowledgeChunk(
                    user_id=owner.id,
                    document_id=document.id,
                    chunk_index=0,
                    content="第一段正文",
                    location="第 1 页",
                    embedding=None,
                ),
                KnowledgeChunk(
                    user_id=other.id,
                    document_id=document.id,
                    chunk_index=1,
                    content="他人分块",
                    location="第 2 页",
                    embedding=None,
                ),
            ]
        )
        user_id, document_id = owner.id, document.id

    class LoaderWorker:
        sessions = database

        @staticmethod
        def _set_reading_sources(_claim):
            pass

    runtime = SimpleNamespace(context=SimpleNamespace(worker=LoaderWorker(), claim=object()))
    result = load_document_chunks({"user_id": user_id, "document_id": document_id}, runtime)

    assert result["document_name"] == "植物生态.txt"
    assert [chunk["chunkIndex"] for chunk in result["document_chunks"]] == [0, 2]
    assert [chunk["text"] for chunk in result["document_chunks"]] == ["第一段正文", "第三段正文"]


def test_full_document_loader_rejects_documents_without_chunks(database):
    with database.begin() as session:
        owner = User(app_id="test-wechat", openid=uuid4().hex)
        session.add(owner)
        session.flush()
        user_id = owner.id
    document_id = _insert_document(database, user_id)

    class LoaderWorker:
        sessions = database

        @staticmethod
        def _set_reading_sources(_claim):
            pass

    runtime = SimpleNamespace(context=SimpleNamespace(worker=LoaderWorker(), claim=object()))
    with pytest.raises(AIError, match="没有可读取的正文内容"):
        load_document_chunks({"user_id": user_id, "document_id": document_id}, runtime)


@pytest.mark.parametrize("status", ["FAILED", "CHUNKING"])
def test_full_document_loader_rejects_unready_documents(database, status):
    with database.begin() as session:
        owner = User(app_id="test-wechat", openid=uuid4().hex)
        session.add(owner)
        session.flush()
        user_id = owner.id
    document_id = _insert_document(database, user_id, status=status)

    class LoaderWorker:
        sessions = database

        @staticmethod
        def _set_reading_sources(_claim):
            pass

    runtime = SimpleNamespace(context=SimpleNamespace(worker=LoaderWorker(), claim=object()))
    with pytest.raises(AIError, match="所选资料已不可用"):
        load_document_chunks({"user_id": user_id, "document_id": document_id}, runtime)


def test_full_document_loader_does_not_read_another_users_document(database):
    with database.begin() as session:
        owner = User(app_id="test-wechat", openid=uuid4().hex)
        other = User(app_id="test-wechat", openid=uuid4().hex)
        session.add_all([owner, other])
        session.flush()
        owner_id, other_id = owner.id, other.id
    document_id = _insert_document(database, other_id)

    class LoaderWorker:
        sessions = database

        @staticmethod
        def _set_reading_sources(_claim):
            pass

    runtime = SimpleNamespace(context=SimpleNamespace(worker=LoaderWorker(), claim=object()))
    with pytest.raises(AIError, match="所选资料已不可用"):
        load_document_chunks({"user_id": owner_id, "document_id": document_id}, runtime)


def test_full_document_loader_rejects_a_deleted_document(database):
    with database.begin() as session:
        owner = User(app_id="test-wechat", openid=uuid4().hex)
        session.add(owner)
        session.flush()
        user_id = owner.id
    missing_id = str(uuid4())

    class LoaderWorker:
        sessions = database

        @staticmethod
        def _set_reading_sources(_claim):
            pass

    runtime = SimpleNamespace(context=SimpleNamespace(worker=LoaderWorker(), claim=object()))
    with pytest.raises(AIError, match="所选资料已不可用"):
        load_document_chunks({"user_id": user_id, "document_id": missing_id}, runtime)
