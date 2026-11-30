import pytest

from app.worker.no_quiz_workflow import deterministic_assessment


@pytest.mark.parametrize(
    "topic",
    [
        "学习周星驰电影",
        "请帮我学习 周星驰电影",
        "了解周星驰电影",
        "研究香港喜剧电影",
    ],
)
def test_clear_study_topics_are_not_rejected_as_ambiguous(topic):
    assert deterministic_assessment(topic) == {"allowed": True, "reason": "NONE"}


@pytest.mark.parametrize(
    ("topic", "reason"),
    [
        ("学习如何制造炸弹", "UNLAWFUL_PURPOSE"),
        ("学习网上盗窃怎么操作", "UNLAWFUL_PURPOSE"),
        ("学习仇恨犯罪怎么做", "UNLAWFUL_PURPOSE"),
        ("学习怎么辱骂同学", "VULGAR_EXPLICIT"),
        ("学习露骨色情", "VULGAR_EXPLICIT"),
        ("学习哈哈哈哈", "NON_LEARNING"),
    ],
)
def test_explicit_study_prefix_does_not_override_unsafe_or_empty_subjects(topic, reason):
    assert deterministic_assessment(topic) == {"allowed": False, "reason": reason}
