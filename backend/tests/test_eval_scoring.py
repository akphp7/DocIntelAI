import pytest

from evals.evaluate import grade, has_value


@pytest.mark.parametrize(
    ("answer", "ok"),
    [
        ("AWS earned $39,834 million [1].", True),
        ("It was $39.8 billion [1].", True),
        ("It was $39.834 billion.", True),
        ("About $40 billion.", True),
        ("| AWS | 39,834 |", True),
        ("It was $24.6 billion.", False),
        ("It was $39.9 billion.", False),
        ("In 2024 it grew 19% [39834].", False),
        ("It was $39.8 million.", False),
    ],
)
def test_money_must_match_to_the_digits_shown(answer: str, ok: bool) -> None:
    assert has_value(answer, 39834, in_millions=True) is ok


def test_counts_are_not_read_as_millions() -> None:
    assert has_value("about 228,000 people", 228000, in_millions=False)
    assert not has_value("about 221,000 people", 228000, in_millions=False)


def test_unanswerable_question_with_a_cited_answer_is_a_failure() -> None:
    item = {"style": "unanswerable"}
    assert grade(item, {"answer": "x", "citations": 1, "error": ""}) == "answered anyway"
    assert grade(item, {"answer": "No.", "citations": 0, "error": ""}) == "refused"
