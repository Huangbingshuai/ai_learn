"""Contracts and local checks for blind question review."""

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domain.quizzes import (
    MAX_WHOLE_DOCUMENT_QUESTIONS,
    TOTAL_QUESTIONS,
    Identifier,
    validate_chinese_prose,
)

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
SearchQuery = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
ABSENCE_BASED_EXCLUSION = re.compile(
    r"(?:资料|材料|原文|文中|证据)(?:中|里)?(?:并没有|没有|未曾|未|并未)(?:明确)?"
    r"(?:提及|提到|列出|说明|描述|出现|涵盖)|"
    r"(?:资料|材料|原文|文中|证据)(?:中|里)?(?:没有|未|并未)(?:任何|明确)?"
    r"(?:相关)?(?:信息|依据|记载|内容)|"
    r"(?:没有|未|并未)被(?:资料|材料|原文|文中)?(?:提及|提到|列出|说明)|"
    r"(?:资料|材料|原文|文中)(?:中|里)?没有(?:出现|提及|提到)|"
    r"未见(?:于|在)(?:资料|材料|原文|文中|证据)|"
    r"(?:资料|材料|原文|文中|证据)(?:中|里)?找不到|"
    r"(?:资料|材料|原文|文中|证据)(?:中|里)?(?:无法|不足以|不能)(?:直接)?"
    r"(?:证明|支持|推出|确认)|"
    r"没有(?:可靠)?证据(?:表明|证明|支持|显示|说明)|"
    r"not (?:mentioned|listed|supported|found|covered|included) in "
    r"(?:the )?(?:source|material|evidence)",
    re.IGNORECASE,
)


class ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Citation(ReviewModel):
    evidenceId: Identifier
    excerptId: Identifier | None = None
    quote: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=240)]
        | None
    ) = None

    @model_validator(mode="after")
    def requires_excerpt_or_quote(self):
        if self.excerptId is None and self.quote is None:
            raise ValueError("A citation must select a source excerpt or include an exact quote")
        return self


class OptionReview(ReviewModel):
    optionId: Identifier
    status: Literal["supported", "excluded", "unknown"]
    reason: ShortText
    citations: list[Citation] = Field(max_length=8)
    searchQuery: SearchQuery | None = None

    @model_validator(mode="after")
    def reason_is_chinese(self):
        validate_chinese_prose(self.reason)
        return self


class QuestionReview(ReviewModel):
    questionId: Identifier
    learningValue: bool
    unambiguous: bool
    options: list[OptionReview] = Field(max_length=6)
    duplicateOf: Identifier | None = None


class TakeawayReview(ReviewModel):
    index: int = Field(ge=0, lt=8)
    citations: list[Citation] = Field(max_length=8)


class GroundedReview(ReviewModel):
    questions: list[QuestionReview] = Field(max_length=MAX_WHOLE_DOCUMENT_QUESTIONS)
    takeaways: list[TakeawayReview] = Field(max_length=8)
    coverageIssue: ShortText | bool | None = None


@dataclass(frozen=True)
class ReviewResult:
    quiz: dict | None
    issues: list[str]
    queries: list[str]
    passed_questions: list[dict]
    findings: list[dict]
    passed_takeaways: list[dict]


def evidence_excerpts(text: str) -> dict[str, str]:
    normalized = " ".join(text.split())
    excerpts = {}
    start = 0
    while start < len(normalized):
        limit = min(start + 240, len(normalized))
        end = limit
        if limit < len(normalized):
            ends = [
                match.end() + start
                for match in re.finditer(r"[。！？；]|[.!?;](?=\s)", normalized[start:limit])
                if match.end() >= 100
            ]
            if ends:
                end = ends[-1]
        excerpts[f"s{len(excerpts) + 1}"] = normalized[start:end].strip()
        start = end - 24 if end == limit and limit < len(normalized) else end
    return excerpts


def _review_evidence(item: dict) -> dict:
    return {
        **{
            key: item[key]
            for key in ("evidenceId", "sourceTitle", "sourcePublishedAt")
            if item.get(key)
        },
        "excerpts": [
            {"excerptId": key, "text": text}
            for key, text in evidence_excerpts(item["text"]).items()
        ],
    }


def review_input(topic: dict, quiz: dict) -> dict:
    return {
        "topic": {
            "title": topic["title"],
            "scope": topic.get("scope", ""),
            "evidence": [_review_evidence(e) for e in topic["evidence"]],
        },
        "questions": [
            {key: question[key] for key in ("questionId", "type", "stem", "options")}
            for question in quiz["questions"]
        ],
        "takeaways": [
            {"index": index, "text": item["text"]} for index, item in enumerate(quiz["takeaways"])
        ],
    }


def _citation_ids(
    citations: list[Citation], sources: dict[str, tuple[str, dict[str, str]]]
) -> list[str]:
    if not citations:
        return []
    ids = []
    for citation in citations:
        material = sources.get(citation.evidenceId)
        if material is None:
            return []
        text, excerpts = material
        if citation.excerptId is not None:
            if citation.excerptId not in excerpts:
                return []
            text = excerpts[citation.excerptId]
        if citation.quote is not None and " ".join(citation.quote.split()) not in text:
            return []
        ids.append(citation.evidenceId)
    return list(dict.fromkeys(ids))


def _exact_items(actual: list, expected: list) -> bool:
    return len(actual) == len(expected) and set(actual) == set(expected)


def _question_review(
    question: dict,
    verdict: QuestionReview,
    sources: dict[str, tuple[str, dict[str, str]]],
    question_ids: list[str],
) -> tuple[dict | None, list[str], list[str], list[dict]]:
    question_id = question["questionId"]
    findings = []

    def question_finding(code: str, reason: str) -> dict:
        return {
            "questionId": question_id,
            "stem": question["stem"],
            "optionId": None,
            "optionText": None,
            "issueCode": code,
            "reason": reason,
            "evidenceIds": [],
        }

    if not verdict.learningValue:
        issue = f"{question_id} 请换成与学习目标相关且值得掌握的考点。"
        return None, [issue], [], [question_finding("low_learning_value", issue)]
    if not verdict.unambiguous:
        issue = f"{question_id} 存在会改变答案的歧义，请重写题干或选项。"
        return None, [issue], [], [question_finding("ambiguous_question", issue)]
    if verdict.duplicateOf is not None:
        message = "重复考点，请更换。" if verdict.duplicateOf in question_ids else "重复题号无效。"
        issue = f"{question_id} {message}"
        return None, [issue], [], [question_finding("duplicate_question", issue)]

    options = {item.optionId: item for item in verdict.options}
    if not _exact_items(
        [item.optionId for item in verdict.options],
        [item["optionId"] for item in question["options"]],
    ):
        issue = f"{question_id} 核验未逐一覆盖全部选项。"
        return None, [issue], [], [question_finding("incomplete_option_review", issue)]

    issues, queries, ids, lines = [], [], [], []
    supported, excluded = set(), set()
    binary_evidence = []
    if (
        question["type"] == "judge"
        and [option["text"] for option in question["options"]] == ["正确", "错误"]
        and {row.status for row in verdict.options} == {"supported", "excluded"}
    ):
        binary_evidence = next(
            (refs for row in verdict.options if (refs := _citation_ids(row.citations, sources))),
            [],
        )
    for index, option in enumerate(question["options"]):
        option_id = option["optionId"]
        decision = options[option_id]
        try:
            validate_chinese_prose(decision.reason)
        except ValueError:
            issue = f"{question_id} {option_id} 的判定理由必须使用简体中文。"
            issues.append(issue)
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "non_chinese_reason",
                    "reason": decision.reason,
                    "evidenceIds": _citation_ids(decision.citations, sources),
                }
            )
            continue
        label = option["text"] if question["type"] == "judge" else chr(65 + index)
        if decision.status == "excluded" and ABSENCE_BASED_EXCLUSION.search(decision.reason):
            issue = (
                f"{question_id} {label} 不能仅因资料未提及而判错；需要正面反证，否则应补查或换题。"
            )
            issues.append(issue)
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "absence_based_exclusion",
                    "reason": decision.reason,
                    "evidenceIds": _citation_ids(decision.citations, sources),
                }
            )
            if decision.searchQuery:
                queries.append(decision.searchQuery)
            continue
        if decision.status == "unknown":
            issue = f"{question_id} {label} 依据不足或不能可靠判定。"
            issues.append(issue)
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "unknown_option",
                    "reason": decision.reason,
                    "evidenceIds": _citation_ids(decision.citations, sources),
                }
            )
            if decision.searchQuery:
                queries.append(decision.searchQuery)
            continue
        citations = _citation_ids(decision.citations, sources)
        if not decision.citations and binary_evidence:
            citations = binary_evidence
        if not citations:
            issue = f"{question_id} {label} 缺少有效的原文引用。"
            issues.append(issue)
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "citation_missing",
                    "reason": decision.reason,
                    "evidenceIds": _citation_ids(decision.citations, sources),
                }
            )
            continue
        if re.search(r"\bweb-\d+\b|(?:选项\s*[A-F]|\b[A-F]\s*项)", decision.reason):
            issue = f"{question_id} {label} 的解释包含不确定的编号引用。"
            issues.append(issue)
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "invalid_reference",
                    "reason": decision.reason,
                    "evidenceIds": citations,
                }
            )
            continue
        ids.extend(citations)
        if decision.status == "supported":
            supported.add(option_id)
            lines.append(f"{label} 符合。{decision.reason}")
        else:
            excluded.add(option_id)
            lines.append(f"{label} 不符合。{decision.reason}")

    answer = set(question["correctOptionIds"])
    if supported - answer or excluded & answer:
        issue = f"{question_id} 独立核验结果与拟定答案不一致，请修正题目。"
        issues.append(issue)
        for option_id in sorted((supported - answer) | (excluded & answer)):
            option = next(item for item in question["options"] if item["optionId"] == option_id)
            decision = options[option_id]
            findings.append(
                {
                    "questionId": question_id,
                    "stem": question["stem"],
                    "optionId": option_id,
                    "optionText": option["text"],
                    "issueCode": "answer_mismatch",
                    "reason": decision.reason,
                    "evidenceIds": _citation_ids(decision.citations, sources),
                }
            )
    if question["type"] == "multi" and supported == set(options):
        issue = f"{question_id} 全部选项都符合题意，请替换干扰项。"
        issues.append(issue)
        findings.append(question_finding("no_distractor", issue))
    if issues:
        return None, issues, queries, findings

    ids = list(dict.fromkeys(ids))
    explanation = " ".join(lines)
    if len(ids) > 8 or len(explanation) > 500:
        issue = f"{question_id} 核验所需讲解或出处超出长度要求。"
        return None, [issue], [], [question_finding("review_output_too_long", issue)]
    return {**question, "explanation": explanation, "evidenceIds": ids}, [], [], []


def evaluate_review(
    topic: dict,
    quiz: dict,
    verdict: GroundedReview,
    *,
    known_question_ids: list[str] | None = None,
) -> ReviewResult:
    question_ids = [question["questionId"] for question in quiz["questions"]]
    known_question_ids = known_question_ids or question_ids
    if not _exact_items([row.questionId for row in verdict.questions], question_ids):
        return ReviewResult(None, ["核验未逐一覆盖全部题目。"], [], [], [], [])
    indexes = list(range(len(quiz["takeaways"])))
    if not _exact_items([row.index for row in verdict.takeaways], indexes):
        return ReviewResult(None, ["知识要点核验未完整覆盖。"], [], [], [], [])
    rows = {item.questionId: item for item in verdict.questions}
    sources = {
        item["evidenceId"]: (" ".join(item["text"].split()), evidence_excerpts(item["text"]))
        for item in topic["evidence"]
    }
    issues = ["题组考点覆盖存在缺陷。"] if verdict.coverageIssue else []
    queries = []
    questions = []
    findings = []
    for question in quiz["questions"]:
        reviewed, defects, missing, question_findings = _question_review(
            question, rows[question["questionId"]], sources, known_question_ids
        )
        issues.extend(defects)
        queries.extend(missing)
        findings.extend(question_findings)
        if reviewed is not None:
            questions.append(reviewed)

    takeaways = []
    takeaways_by_index = {item.index: item for item in verdict.takeaways}
    for index, takeaway in enumerate(quiz["takeaways"]):
        ids = _citation_ids(takeaways_by_index[index].citations, sources)
        if ids:
            takeaways.append({**takeaway, "evidenceIds": ids})
        else:
            issues.append("知识要点缺少有效的原文引用。")

    if verdict.coverageIssue:
        findings.append(
            {
                "questionId": None,
                "stem": None,
                "optionId": None,
                "optionText": None,
                "issueCode": "coverage_issue",
                "reason": str(verdict.coverageIssue),
                "evidenceIds": [],
            }
        )
    if len(takeaways) != len(quiz["takeaways"]):
        findings.append(
            {
                "questionId": None,
                "stem": None,
                "optionId": None,
                "optionText": None,
                "issueCode": "takeaway_citation_missing",
                "reason": "知识要点缺少有效的原文引用。",
                "evidenceIds": [],
            }
        )
    if issues:
        return ReviewResult(
            None, issues, list(dict.fromkeys(queries))[:2], questions, findings, takeaways
        )
    final_quiz = {**quiz, "questions": questions, "takeaways": takeaways}
    return ReviewResult(final_quiz, [], [], questions, [], takeaways)
