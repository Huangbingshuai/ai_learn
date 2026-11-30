import re
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.topics import normalize

TOTAL_QUESTIONS = 12
MAX_WHOLE_DOCUMENT_QUESTIONS = 24
LEGACY_QUESTION_COUNTS = frozenset({12, 20})
RULES_VERSION = "quiz-v3"
GRAPH_RULES_VERSION = RULES_VERSION
RAG_RULES_VERSION = "rag-v2"
WEBPAGE_RULES_VERSION = "webpage-v1"
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
QuestionType = Literal["single", "multi", "judge"]
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_LATIN_WORD = re.compile(r"\b[A-Za-z]+(?:['’-][A-Za-z]+)*\b")
_ENGLISH_GRAMMAR = re.compile(
    r"\b(?:a|an|the|is|are|was|were|be|been|being|am|do|does|did|has|have|had|"
    r"what|which|who|whom|whose|when|where|why|how|and|or|but|of|to|for|from|"
    r"in|on|at|by|with|without|that|this|these|those|it|its|they|them|their|"
    r"can|could|will|would|should|must|may|might|if|than|then|as|into|over|under)\b",
)


def validate_chinese_prose(value: str) -> str:
    """Require Chinese prose while allowing necessary English technical terms."""
    chinese_chars = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", value))
    words = _LATIN_WORD.findall(value)
    grammar_words = len(_ENGLISH_GRAMMAR.findall(value))
    latin_chars = len(_LATIN_LETTER.findall(value))
    title_case_term = bool(words) and all(word[:1].isupper() for word in words)

    if not chinese_chars:
        raise ValueError("面向中国用户的题目文字必须以中文表达；必要的英文术语需放在中文表述中")
    if chinese_chars and (
        grammar_words >= 2
        or (len(words) >= 4 and not title_case_term and latin_chars > max(10, chinese_chars * 2))
    ):
        raise ValueError("面向中国用户的题目内容必须以中文表达，不能夹带英文句子")
    return value


class QuizModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Option(QuizModel):
    optionId: Identifier
    text: str = Field(min_length=1, max_length=120)

    @field_validator("text")
    @classmethod
    def chinese_text_only(cls, value: str) -> str:
        return validate_chinese_prose(value)


class Takeaway(QuizModel):
    text: str = Field(min_length=1, max_length=240)
    evidenceIds: list[Identifier] = Field(min_length=1, max_length=8)

    @field_validator("text")
    @classmethod
    def chinese_text_only(cls, value: str) -> str:
        return validate_chinese_prose(value)


class Question(QuizModel):
    questionId: Identifier
    type: QuestionType
    stem: str = Field(min_length=1, max_length=300)
    options: list[Option] = Field(min_length=2, max_length=6)
    correctOptionIds: list[Identifier] = Field(min_length=1, max_length=6)
    explanation: str = Field(min_length=1, max_length=500)
    evidenceIds: list[Identifier] = Field(min_length=1, max_length=8)

    @field_validator("stem", "explanation")
    @classmethod
    def chinese_text_only(cls, value: str) -> str:
        return validate_chinese_prose(value)

    @model_validator(mode="after")
    def valid_options(self):
        ids = {option.optionId for option in self.options}
        texts = {normalize(option.text) for option in self.options}
        correct = set(self.correctOptionIds)
        if len(ids) != len(self.options) or len(texts) != len(ids) or "" in texts:
            raise ValueError(f"{self.questionId} has duplicate or empty options")
        if len(correct) != len(self.correctOptionIds) or not correct <= ids:
            raise ValueError(f"{self.questionId} has invalid correct options")
        if self.type == "judge" and [option.text for option in self.options] != ["正确", "错误"]:
            raise ValueError(f"{self.questionId} must list 正确 and 错误")
        if self.type == "multi" and not 2 <= len(correct) < len(ids):
            raise ValueError(f"{self.questionId} requires two correct options and one distractor")
        if self.type != "multi" and len(correct) != 1:
            raise ValueError(f"{self.questionId} must have exactly one correct option")
        return self


class QuizSpec(QuizModel):
    title: str = Field(min_length=1, max_length=100)
    takeaways: list[Takeaway] = Field(min_length=1, max_length=8)
    questions: list[Question] = Field(min_length=1, max_length=MAX_WHOLE_DOCUMENT_QUESTIONS)


def validate_quiz(
    raw: dict,
    topic: dict,
    *,
    strict_options: bool = False,
    allow_partial: bool = False,
    minimum_questions: int = 6,
    maximum_questions: int = TOTAL_QUESTIONS,
) -> QuizSpec:
    spec = QuizSpec.model_validate(raw)
    for question in spec.questions:
        ids = [option.optionId for option in question.options]
        if strict_options and question.type in {"single", "multi"} and ids != list("ABCD"):
            raise ValueError(f"{question.questionId} must have choices A, B, C and D")
    stems = {normalize(q.stem) for q in spec.questions}
    question_count = len(spec.questions)
    if allow_partial:
        if not minimum_questions <= question_count <= maximum_questions:
            raise ValueError(
                f"A partial quiz must contain between {minimum_questions} and {maximum_questions} questions"
            )
        if question_count == maximum_questions and {q.type for q in spec.questions} != {
            "single",
            "multi",
            "judge",
        }:
            raise ValueError("A complete quiz must include single, multi and judge questions")
    elif {q.type for q in spec.questions} != {"single", "multi", "judge"}:
        raise ValueError("Include single, multi and judge questions")
    if (
        (not allow_partial and question_count not in LEGACY_QUESTION_COUNTS)
        or len({q.questionId for q in spec.questions}) != question_count
        or len(stems) != question_count
        or "" in stems
    ):
        raise ValueError("Every question must have a unique ID and stem")
    source_ids = {item["evidenceId"] for item in topic["evidence"]}
    for item in [*spec.questions, *spec.takeaways]:
        citations = set(item.evidenceIds)
        if not citations <= source_ids or len(citations) != len(item.evidenceIds):
            raise ValueError("Every citation must be unique and reference the bound topic")
    return spec
