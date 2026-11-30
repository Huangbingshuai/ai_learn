"""Freeze evidence, replay quiz-v2, and score retrieval and blind question annotations."""

import argparse
import json
import logging
import math
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from random import Random
from time import monotonic

import httpx

from app.domain.quizzes import TOTAL_QUESTIONS, validate_quiz

BACKEND = Path(__file__).resolve().parents[1]
FIXTURES = BACKEND / "tests" / "fixtures" / "quiz_quality"
TOPICS = FIXTURES.parent / "topics"
ISSUES = {
    "ambiguous_scope",
    "answer_omission",
    "explanation_mismatch",
    "false_distractor",
    "low_value",
    "missing_evidence",
    "nonconsecutive_options",
    "over_inference",
    "unbound_explanation_citation",
    "unsupported_answer",
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_fixture(name: str):
    return read_json(FIXTURES / name)


def json_text(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)


def evidence_hash(topic: dict) -> str:
    payload = json.dumps(topic, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def index_rows(rows: Iterable[dict], key: str) -> dict:
    indexed = {}
    for row in rows:
        value = row[key]
        if value in indexed:
            raise ValueError(f"Duplicate {key}: {value}")
        indexed[value] = row
    return indexed


def validate_fixed_v2(candidate: dict, topic: dict) -> dict:
    quiz = validate_quiz(candidate, topic, strict_options=True)
    if len(quiz.questions) != TOTAL_QUESTIONS:
        raise ValueError(f"A new quiz must contain {TOTAL_QUESTIONS} questions")
    return quiz.model_dump(mode="json")


def strict_reference_quiz() -> dict:
    quiz = read_json(TOPICS / "fixed-seasons.json")
    additional_distractors = {
        "seasons-04": "一年内地球公转的方向反转",
        "seasons-10": "某一天的一次潮汐记录",
    }
    for question in quiz["questions"]:
        option_ids = {}
        for letter, option in zip("ABCD", question["options"]):
            option_ids[option["optionId"]] = letter
            option["optionId"] = letter
        question["correctOptionIds"] = [
            option_ids[option_id] for option_id in question["correctOptionIds"]
        ]
        if distractor := additional_distractors.get(question["questionId"]):
            question["options"].append({"optionId": "D", "text": distractor})
    return quiz


def run_fixed_v2(model, topic: dict, *, grounded: bool = False) -> dict:
    """Run a fixed-evidence model arm with the current strict structure."""
    from app.worker.ai import AIError
    from app.worker.quality import evaluate_review
    from app.worker.queue import _validation_issues

    started = monotonic()
    calls = []
    attempts = []

    def call(stage, *args):
        calls.append(stage)
        return getattr(model, stage)(topic, *args)

    quiz = None
    published = False
    error = None
    try:
        candidate = call("generate_grounded" if grounded else "generate")
        for attempt in range(2):
            issues = []
            try:
                quiz = validate_fixed_v2(candidate, topic)
            except ValueError as exc:
                quiz = None
                issues = _validation_issues(exc, candidate)
            if quiz is not None:
                if grounded:
                    reviewed = evaluate_review(topic, quiz, call("review_grounded", quiz))
                    issues = reviewed.issues
                    if reviewed.quiz is not None:
                        quiz = reviewed.quiz
                else:
                    verdict = call("review", quiz)
                    if not verdict["accepted"]:
                        issues = verdict["issues"] or ["事实核验未通过"]
            attempts.append({"structureAccepted": quiz is not None, "issues": issues})
            if not issues:
                published = True
                break
            if attempt == 0:
                repair = "repair_grounded" if grounded else "repair"
                candidate = call(repair, quiz if quiz is not None else candidate, issues)
        if not published:
            error = "GENERATION_QUALITY_FAILED"
    except AIError as exc:
        error = exc.code
    return {
        "published": published,
        "quiz": quiz if published else None,
        "error": error,
        "attempts": attempts,
        "stages": calls,
        "latencyMs": round((monotonic() - started) * 1000),
        "cost": None,
    }


def audit_question(case: dict) -> dict:
    # Embed one target in the complete fixture so the production domain validator runs
    # without either inferring the semantic labels or introducing unrelated structure errors.
    reference_quiz = strict_reference_quiz()
    reference_evidence = read_json(TOPICS / "seasons.v1.json")["evidence"]
    question = case["question"]
    for index, reference in enumerate(reference_quiz["questions"]):
        if reference["type"] == question["type"]:
            reference_quiz["questions"][index] = question
            break
    topic = {"evidence": [*case["topic"]["evidence"], *reference_evidence]}
    try:
        validate_fixed_v2(reference_quiz, topic)
        structure_accepted = True
    except ValueError:
        structure_accepted = False
    return {
        "caseId": case["id"],
        "domain": case["domain"],
        "v2StructureAccepted": structure_accepted,
        "expectedPublish": case["expected"]["publish"],
        "issues": case["expected"]["issues"],
    }


def baseline() -> dict:
    topic = read_json(TOPICS / "seasons.v1.json")
    topic["scope"] = "理解地轴倾斜、公转及两半球的季节性日照差异"
    quiz = strict_reference_quiz()

    class Replay:
        def generate(self, _topic):
            return quiz

        def review(self, _topic, _quiz):
            return {"accepted": True, "issues": []}

    result = run_fixed_v2(Replay(), topic)
    return {
        "rulesVersion": "quiz-v2",
        "strictOptions": True,
        "kind": "deterministic_fixture_and_structural_audit",
        "fixedRun": {
            "topicKey": topic["topicKey"],
            "evidenceHash": evidence_hash(topic),
            "published": result["published"],
            "stages": result["stages"],
            "questionCount": len(result["quiz"]["questions"]) if result["published"] else 0,
        },
        "acceptance": [audit_question(case) for case in read_fixture("acceptance.json")],
        "storedRegressions": [
            audit_question(case) for case in read_fixture("wusong-regressions.json")
        ],
    }


def freeze(cases: list[dict], captures: list[dict]) -> list[dict]:
    """Bind one selected, annotated public evidence snapshot to each paired request."""
    indexed = index_rows(cases, "id")
    for capture in index_rows(captures, "caseId").values():
        if capture["caseId"] not in indexed:
            raise ValueError(f"Unknown case {capture['caseId']}")
    frozen = []
    for capture in captures:
        case = indexed[capture["caseId"]]
        topic = capture["topic"]
        if not topic["evidence"]:
            raise ValueError(f"No evidence to freeze for {case['id']}")
        index_rows(topic["evidence"], "evidenceId")
        frozen.append(
            {
                "id": case["id"],
                "domain": case["domain"],
                "input": case["input"],
                "evidenceHash": evidence_hash(topic),
                "topic": topic,
            }
        )
    return frozen


class UsageLog(logging.Handler):
    def __init__(self):
        super().__init__()
        self.calls = []

    def emit(self, record: logging.LogRecord):
        if hasattr(record, "ai_task"):
            from app.worker.ai import current_usage_collector

            target = current_usage_collector()
            if target is None:
                target = self.calls
            target.append(
                {
                    field: getattr(record, field, None)
                    for field in (
                        "ai_task",
                        "input_tokens",
                        "cached_input_tokens",
                        "output_tokens",
                        "total_tokens",
                        "duration_ms",
                        "ai_provider",
                        "ai_model",
                    )
                }
            )


MATRIX_ARMS = {
    "baseline_qwen_flash": {stage: "qwen-flash" for stage in (
        "planning", "sources", "generation", "review", "repair"
    )},
    "qwen37_flash_all": {stage: "qwen3.7-flash-2026-07-15" for stage in (
        "planning", "sources", "generation", "review", "repair"
    )},
    "qwen_plus_generation_repair": {
        **{stage: "qwen-flash" for stage in ("planning", "sources", "review")},
        "generation": "qwen-plus-2025-12-01",
        "repair": "qwen-plus-2025-12-01",
    },
}


class StageRoutedProxy:
    def __init__(
        self, clients: dict[str, object], arm: str, calls: list[dict], policies: dict
    ):
        self.clients = clients
        self.arm = arm
        self.calls = calls
        self.policies = policies
        self.provider = "qwen"
        self.model = policies[arm]["generation"]

    def __getattr__(self, name: str):
        stage = {
            "resolve_topic": "planning", "plan_topic": "planning",
            "select_sources": "sources", "assess_sources": "sources",
            "generate": "generation", "generate_grounded": "generation",
            "review": "review", "review_grounded": "review",
            "repair": "repair", "repair_grounded": "repair",
        }.get(name)
        if stage is None:
            raise AttributeError(name)
        client = self.clients[self.policies[self.arm][stage]]
        operation = getattr(client, name)

        def invoke(*args, **kwargs):
            from app.worker.ai import collect_model_usage

            started = monotonic()
            before = len(self.calls)
            try:
                with collect_model_usage(self.calls):
                    result = operation(*args, **kwargs)
            except Exception:
                for row in self.calls[before:]:
                    row.update(
                        stage=stage,
                        status="failed",
                        provider="qwen",
                        model=client.model,
                    )
                if len(self.calls) == before:
                    self.calls.append({"stage": stage, "provider": "qwen", "model": client.model,
                                       "status": "failed", "duration_ms": round((monotonic() - started) * 1000),
                                       "input_tokens": None, "output_tokens": None,
                                       "cached_input_tokens": None})
                raise
            rows = self.calls[before:]
            if not rows:
                self.calls.append({"stage": stage, "provider": "qwen", "model": client.model,
                                   "status": "succeeded", "duration_ms": round((monotonic() - started) * 1000),
                                   "input_tokens": None, "output_tokens": None,
                                   "cached_input_tokens": None})
            for row in rows:
                row.update(stage=stage, status="succeeded", provider="qwen", model=client.model)
            return result

        return invoke


def capture_matrix(
    frozen: list[dict],
    seed: int = 20261127,
    resume: Path | None = None,
    workers: int = 4,
    arms: list[str] | None = None,
) -> None:
    """Interleave selected frozen-evidence strategies with stage-level usage capture."""
    from app.config import Settings
    from app.worker.ai import QwenAI
    from app.worker.costs import estimate_call_cost

    settings = Settings()
    key = settings.dashscope_api_key.get_secret_value()
    if not key:
        raise ValueError("Configure DASHSCOPE_API_KEY before running the model matrix")
    policies = {arm: MATRIX_ARMS[arm] for arm in (arms or list(MATRIX_ARMS))}
    if not policies:
        raise ValueError("Select at least one model arm")
    models = {model for policy in policies.values() for model in policy.values()}
    clients = {
        model: QwenAI(key, model, settings.model_timeout, settings.dashscope_base_url)
        for model in models
    }
    logger = logging.getLogger("app.worker.ai")
    usage = UsageLog()
    old_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(usage)
    try:
        cases = index_rows(frozen, "id")
        schedule = matrix_schedule(list(cases), seed, list(policies))
        completed = set()
        if resume:
            for row in read_runs(resume):
                completed.add((row["caseId"], row["arm"]))

        def run_one(sequence: int, case_id: str, arm: str) -> dict:
            case = cases[case_id]
            topic = case["topic"]
            if evidence_hash(topic) != case["evidenceHash"]:
                raise ValueError(f"Changed frozen evidence for {case_id}")
            calls: list[dict] = []
            observed_at = datetime.now(UTC).isoformat()
            model = StageRoutedProxy(clients, arm, calls, policies)
            result = run_fixed_v2(model, topic, grounded=True)
            costs = [estimate_call_cost(row) for row in calls]
            total_cost = sum(costs) if costs and all(value is not None for value in costs) else None
            return {
                "caseId": case_id,
                "evidenceHash": case["evidenceHash"],
                "observedAt": observed_at,
                "seed": seed,
                "sequence": sequence,
                "arm": arm,
                "stageModelPolicy": policies[arm],
                "thinking": "disabled",
                "callBudget": {"maxCalls": settings.max_generation_calls, "repairs": 1},
                "strictOptions": True,
                "topic": topic,
                "eligible": True,
                "usage": calls,
                "cost": total_cost,
                **result,
            }

        pending = [
            (sequence, case_id, arm)
            for sequence, (case_id, arm) in enumerate(schedule, 1)
            if (case_id, arm) not in completed
        ]
        if workers < 1 or workers > 8:
            raise ValueError("workers must be between 1 and 8")
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(run_one, sequence, case_id, arm): (sequence, case_id, arm)
                for sequence, case_id, arm in pending
            }
            for future in as_completed(futures):
                emit_row(future.result())
    finally:
        logger.removeHandler(usage)
        logger.setLevel(old_level)


def matrix_schedule(
    case_ids: list[str], seed: int, arms: list[str] | None = None
) -> list[tuple[str, str]]:
    schedule = [(case_id, arm) for case_id in case_ids for arm in (arms or MATRIX_ARMS)]
    Random(seed).shuffle(schedule)
    return schedule


def capture_fixed(frozen: list[dict], *, grounded: bool) -> None:
    from app.config import Settings
    from app.worker.ai import build_ai

    model = build_ai(Settings())
    logger = logging.getLogger("app.worker.ai")
    usage = UsageLog()
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(usage)
    try:
        for case in index_rows(frozen, "id").values():
            topic = case["topic"]
            if evidence_hash(topic) != case["evidenceHash"]:
                raise ValueError(f"Changed frozen evidence for {case['id']}")
            observed_at = datetime.now(UTC).isoformat()
            usage.calls = []
            result = run_fixed_v2(model, topic, grounded=grounded)
            emit_row(
                {
                    "caseId": case["id"],
                    "evidenceHash": case["evidenceHash"],
                    "observedAt": observed_at,
                    "arm": "grounded" if grounded else "quiz-v2",
                    "strictOptions": True,
                    "model": model.model,
                    "provider": model.provider,
                    "topic": topic,
                    "eligible": True,
                    "usage": usage.calls,
                    **result,
                }
            )
    finally:
        logger.removeHandler(usage)
        logger.setLevel(previous_level)


def builtin_captures(cases: list[dict]) -> list[dict]:
    indexed = index_rows(cases, "id")
    return [
        {
            "caseId": case_id,
            "topic": {
                **read_json(TOPICS / f"{case_id}.v1.json"),
                "scope": indexed[case_id]["input"],
            },
        }
        for case_id in ("seasons", "moon")
    ]


def emit_row(row: dict):
    print(json.dumps(row, ensure_ascii=False, allow_nan=False), flush=True)


class ObservedSearch(httpx.BaseTransport):
    def __init__(self, transport: httpx.BaseTransport):
        self.transport = transport
        self.requests = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        trace = {"endpoint": request.url.path, "payload": payload, "status": None, "credits": None}
        self.requests.append(trace)
        if "include_usage" not in payload:
            payload["include_usage"] = True
            headers = {
                key: value for key, value in request.headers.items() if key != "content-length"
            }
            request = httpx.Request(
                request.method,
                request.url,
                headers=headers,
                extensions=request.extensions,
                json=payload,
            )
        response = self.transport.handle_request(request)
        trace["status"] = response.status_code
        response.read()
        if response.is_success:
            body = response.json()
            usage = body.get("usage") if isinstance(body, dict) else None
            credits = usage.get("credits") if isinstance(usage, dict) else None
            trace["credits"] = credits if type(credits) is int and credits >= 0 else None
        return response


def capture_retrieval_case(case: dict, strategy: dict, search, observed: ObservedSearch) -> dict:
    from app.worker.ai import AIError
    from app.worker.search import MAX_EXTRACT_URLS, MAX_PASSAGES

    observed.requests = []
    observed_at = datetime.now(UTC).isoformat()
    started = monotonic()
    errors, passages = [], []
    queries = case["queries"]
    if strategy["adapter"] == "legacy":
        try:
            passages = search.passages(queries)
        except AIError as exc:
            errors.append(exc.code)
    else:
        found = {}
        for query in queries:
            try:
                result = search.search_one(
                    query,
                    depth=strategy["depthByScenario"].get(case["scenario"], strategy["depth"]),
                    max_age_hours=(
                        24
                        if strategy["cache"] == "24h"
                        or (strategy["cache"] == "fresh_only" and case["scenario"] == "fresh")
                        else None
                    ),
                )
                passages.extend(result.passages)
                found.update({source.url: source for source in result.urls})
            except AIError as exc:
                errors.append(exc.code)
        if strategy["extract"] and found:
            confirmed = {passage["sourceUrl"] for passage in passages}
            missing = [url for url in found if url not in confirmed][:MAX_EXTRACT_URLS]
            if missing:
                try:
                    result = search.extract(missing, queries[-1])
                    passages.extend(result.passages)
                    if result.failed_urls:
                        errors.append("EXTRACT_PARTIAL_FAILURE")
                except AIError as exc:
                    errors.append(exc.code)
        unique = {(row["sourceUrl"], row["text"]): row for row in passages}
        passages = list(unique.values())[:MAX_PASSAGES]
    return {
        "caseId": case["id"],
        "strategy": strategy["id"],
        "queries": queries,
        "observedAt": observed_at,
        "requests": observed.requests,
        "credits": known_sum(observed.requests, "credits"),
        "latencyMs": round((monotonic() - started) * 1000),
        "partialFailure": bool(errors)
        and any(
            row["status"] is not None and 200 <= row["status"] < 300 for row in observed.requests
        ),
        "recovered": None,
        "errors": errors,
        "passages": [
            {
                **row,
                "evidenceId": f"p{index}",
                "usable": None,
                "duplicate": None,
                "corePointIds": [],
                "keySourceIds": [],
            }
            for index, row in enumerate(passages, 1)
        ],
    }


def capture_retrieval(cases: list[dict], strategies: list[dict], seed: int):
    from app.config import Settings
    from app.worker.search import TavilySearch

    settings = Settings()
    api_key = settings.tavily_api_key.get_secret_value()
    if not api_key:
        raise ValueError("Configure Tavily to capture live retrieval results")
    random = Random(seed)
    with httpx.HTTPTransport() as transport:
        observed = ObservedSearch(transport)
        search = TavilySearch(api_key, settings.search_timeout, observed)
        for case in cases:
            ordered = random.sample(strategies, len(strategies))
            for strategy in ordered:
                emit_row(capture_retrieval_case(case, strategy, search, observed))


def read_runs(path: Path) -> list[dict]:
    contents = path.read_text(encoding="utf-8").strip()
    if contents.startswith("["):
        return json.loads(contents)
    return [json.loads(line) for line in contents.splitlines() if line.strip()]


def make_blind_review(first: list[dict], second: list[dict], seed: int):
    left, right = (index_rows(rows, "caseId") for rows in (first, second))
    if not left or left.keys() != right.keys():
        raise ValueError("Both runs must cover the same cases")
    random = Random(seed)
    blind, key = [], []
    for case_id in sorted(left):
        a, b = left[case_id], right[case_id]
        if not a["evidenceHash"] or a["evidenceHash"] != b["evidenceHash"]:
            raise ValueError(f"Both runs must use the same evidence: {case_id}")
        if a.get("topic") != b.get("topic"):
            raise ValueError(f"Both runs must use the same evidence: {case_id}")
        if a.get("topic") is not None and evidence_hash(a["topic"]) != a["evidenceHash"]:
            raise ValueError(f"Changed frozen evidence for {case_id}")
        if a.get("eligible", True) != b.get("eligible", True):
            raise ValueError(f"Both runs must agree on request eligibility: {case_id}")
        pair = [("A", a), ("B", b)]
        random.shuffle(pair)
        for arm, run in pair:
            blind_id = f"{random.getrandbits(96):024x}"
            if run["published"]:
                blind.append(
                    {
                        "caseId": case_id,
                        "blindId": blind_id,
                        "topic": run.get("topic"),
                        "quiz": run["quiz"],
                    }
                )
            key.append(
                {
                    "caseId": case_id,
                    "blindId": blind_id,
                    "arm": arm,
                    "published": run["published"],
                    "eligible": run.get("eligible", True),
                    "quiz": run.get("quiz"),
                    "latencyMs": run.get("latencyMs"),
                    "cost": run.get("cost"),
                }
            )
    return blind, key


def fraction(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def p95(rows: list[dict]) -> float | None:
    durations = [row.get("latencyMs") for row in rows]
    if not durations or any(duration is None for duration in durations):
        return None
    return sorted(durations)[math.ceil(len(durations) * 0.95) - 1]


def known_sum(rows: list[dict], key: str) -> float | None:
    values = [row.get(key) for row in rows]
    return sum(values) if values and all(value is not None for value in values) else None


def retrieval_metrics(cases: list[dict], rows: list[dict]) -> dict:
    indexed = index_rows(rows, "caseId")
    expected = index_rows(cases, "id")
    if indexed.keys() != expected.keys() or not expected:
        raise ValueError("A retrieval arm must cover each selected case exactly once")
    total = usable = duplicates = core = core_total = sources = source_total = failures = (
        recovered
    ) = 0
    for case_id, case in expected.items():
        row = indexed[case_id]
        if "queries" in case and row["queries"] != case["queries"]:
            raise ValueError(f"Changed ordered queries for {case_id}")
        passages = row["passages"]
        core_ids = set(case["corePointIds"])
        source_ids = set(case["keySourceIds"])
        covered = set()
        hits = set()
        for passage in passages:
            if type(passage["usable"]) is not bool or type(passage["duplicate"]) is not bool:
                raise ValueError(f"Unlabeled returned passage for {case_id}")
            total += 1
            duplicates += passage["duplicate"]
            if passage["usable"]:
                usable += 1
                covered.update(passage["corePointIds"])
                hits.update(passage["keySourceIds"])
        if not covered <= core_ids or not hits <= source_ids:
            raise ValueError(f"Unknown coverage label for {case_id}")
        core += len(covered)
        core_total += len(core_ids)
        sources += len(hits)
        source_total += len(source_ids)
        if row["partialFailure"]:
            if type(row["recovered"]) is not bool:
                raise ValueError(f"Unlabeled partial failure for {case_id}")
            failures += 1
            recovered += row["recovered"]
    return {
        "requests": len(rows),
        "usableEvidenceRate": fraction(usable, total),
        "corePointCoverage": fraction(core, core_total),
        "keySourceHitRate": fraction(sources, source_total),
        "duplicateRate": fraction(duplicates, total),
        "partialFailureRecoveryRate": fraction(recovered, failures),
        "p95LatencyMs": p95(rows),
        "credits": known_sum(rows, "credits"),
    }


def quiz_metrics(rows: list[dict]) -> dict:
    eligible = [row for row in rows if row["eligible"]]
    published = [row for row in eligible if row["published"]]
    questions = []
    qualified = 0
    for row in published:
        annotations = row["annotations"]
        by_id = index_rows(annotations["questions"], "questionId")
        quiz_questions = index_rows(row["quiz"]["questions"], "questionId")
        if by_id.keys() != quiz_questions.keys():
            raise ValueError("Annotations must cover every published question exactly once")
        labels = [set(item["issues"]) for item in by_id.values()]
        if any(unknown := row_labels - ISSUES for row_labels in labels):
            raise ValueError(f"Unknown question labels: {sorted(unknown)}")
        questions.extend(labels)
        if (
            not any(labels)
            and annotations["takeawaysOk"]
            and len(labels) == TOTAL_QUESTIONS
            and {question["type"] for question in quiz_questions.values()}
            == {
                "single",
                "multi",
                "judge",
            }
        ):
            qualified += 1
    total_questions = len(questions)
    cost = known_sum(eligible, "cost")
    return {
        "requests": len(eligible),
        "publishedGroups": len(published),
        "reviewedQuestions": total_questions,
        "qualifiedGroups": qualified,
        "errorOrAmbiguousQuestionRate": fraction(
            sum(bool(labels - {"low_value"}) for labels in questions), total_questions
        ),
        "lowValueQuestionRate": fraction(
            sum("low_value" in labels for labels in questions), total_questions
        ),
        "leakedGroupRate": fraction(len(published) - qualified, len(published)),
        "qualifiedGroupRate": fraction(qualified, len(eligible)),
        "p95LatencyMs": p95(eligible),
        "costPerQualifiedGroup": cost / qualified if cost is not None and qualified else None,
        "issueCounts": {
            issue: sum(issue in labels for labels in questions) for issue in sorted(ISSUES)
        },
    }


def per_domain(cases, rows, summarize):
    cases_by_id = index_rows(cases, "id")
    groups = {}
    for row in rows:
        domain = cases_by_id[row["caseId"]]["domain"]
        groups.setdefault(domain, []).append(row)
    return {domain: summarize(group) for domain, group in sorted(groups.items())}


def score_blind(key, labels, cases):
    annotations = index_rows(labels, "blindId")
    by_id = index_rows(key, "blindId")
    if annotations.keys() != {blind_id for blind_id, row in by_id.items() if row["published"]}:
        raise ValueError("Blind annotations must cover every published result exactly once")
    reports = {}
    for arm in ("A", "B"):
        rows = [
            {**row, "annotations": annotations.get(row["blindId"])}
            for row in key
            if row["arm"] == arm
        ]
        reports[arm] = {"all": quiz_metrics(rows), "domains": per_domain(cases, rows, quiz_metrics)}
    return reports


def score_retrieval(cases, runs):
    strategies = sorted({row["strategy"] for row in runs})
    if not strategies:
        raise ValueError("Provide at least one retrieval strategy")
    reports = {}
    for strategy in strategies:
        rows = [row for row in runs if row["strategy"] == strategy]

        def summarize(group):
            ids = {row["caseId"] for row in group}
            return retrieval_metrics([case for case in cases if case["id"] in ids], group)

        reports[strategy] = {
            "all": retrieval_metrics(cases, rows),
            "domains": per_domain(cases, rows, summarize),
        }
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("baseline", help="replay fixed fixtures without contacting a provider")
    manifest = commands.add_parser("manifest", help="list public queries and benchmark arms")
    manifest.add_argument("--split", choices=["tuning", "heldout"])
    freeze_command = commands.add_parser(
        "freeze", help="freeze selected evidence for paired quiz runs"
    )
    freeze_command.add_argument("captures", type=Path, nargs="?")
    freeze_command.add_argument("--case", action="append")
    for command in ("capture-v2", "capture-grounded"):
        capture = commands.add_parser(
            command, help="call the configured model against frozen evidence"
        )
        capture.add_argument("frozen", type=Path)
    matrix = commands.add_parser("capture-matrix", help="interleaved stage-model comparison")
    matrix.add_argument("frozen", type=Path)
    matrix.add_argument("--seed", type=int, default=20261127)
    matrix.add_argument("--resume", type=Path)
    matrix.add_argument("--workers", type=int, default=4)
    matrix.add_argument("--arm", action="append", choices=sorted(MATRIX_ARMS))
    search_capture = commands.add_parser("capture-retrieval", help="call Tavily on public cases")
    search_capture.add_argument("--split", choices=["tuning", "heldout"], required=True)
    search_capture.add_argument("--strategy", action="append", required=True)
    search_capture.add_argument("--case", action="append")
    search_capture.add_argument("--seed", type=int, default=20261126)
    blind = commands.add_parser("blind", help="export randomized review input and a private key")
    blind.add_argument("first", type=Path)
    blind.add_argument("second", type=Path)
    blind.add_argument("--key", type=Path, required=True)
    blind.add_argument("--seed", type=int, default=20261126)
    quiz = commands.add_parser("quiz-report", help="score annotated paired quizzes")
    quiz.add_argument("key", type=Path)
    quiz.add_argument("labels", type=Path)
    retrieval = commands.add_parser("retrieval-report", help="score annotated same-query retrieval")
    retrieval.add_argument("runs", type=Path)
    retrieval.add_argument("--split", choices=["tuning", "heldout"], required=True)
    args = parser.parse_args()
    try:
        if args.command in (None, "baseline"):
            output = baseline()
        elif args.command in ("capture-v2", "capture-grounded"):
            capture_fixed(read_json(args.frozen), grounded=args.command == "capture-grounded")
            return
        elif args.command == "capture-matrix":
            capture_matrix(
                read_json(args.frozen), args.seed, args.resume, args.workers, args.arm
            )
            return
        elif args.command == "blind":
            output, key = make_blind_review(
                read_runs(args.first), read_runs(args.second), args.seed
            )
            args.key.write_text(json_text(key) + "\n", encoding="utf-8")
        else:
            cases = read_fixture("retrieval-cases.json")
            if args.command == "manifest":
                output = {
                    "strategies": read_fixture("retrieval-strategies.json"),
                    "cases": [
                        case for case in cases if not args.split or case["split"] == args.split
                    ],
                }
            elif args.command == "freeze":
                captures = read_runs(args.captures) if args.captures else builtin_captures(cases)
                if args.case:
                    indexed = index_rows(captures, "caseId")
                    captures = [indexed[case_id] for case_id in dict.fromkeys(args.case)]
                output = freeze(cases, captures)
            elif args.command == "quiz-report":
                output = score_blind(read_json(args.key), read_runs(args.labels), cases)
            else:
                selection = [case for case in cases if case["split"] == args.split]
                if args.command == "capture-retrieval":
                    if args.case:
                        indexed = index_rows(selection, "id")
                        selection = [indexed[case_id] for case_id in dict.fromkeys(args.case)]
                    indexed = index_rows(read_fixture("retrieval-strategies.json"), "id")
                    strategies = [indexed[key] for key in dict.fromkeys(args.strategy)]
                    capture_retrieval(selection, strategies, args.seed)
                    return
                output = score_retrieval(selection, read_runs(args.runs))
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    print(json_text(output))


if __name__ == "__main__":
    main()
