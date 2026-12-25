import uuid

from app.assistant.outputs import Citation, GroundedAnswer
from app.grounding.validator import PARTIAL_NOTE, keep_confirmed_part, tidy_insufficient


def _answer(text: str, count: int, **kwargs) -> GroundedAnswer:
    citations = [
        Citation(citation_index=i, chunk_id=uuid.uuid4(), excerpt="x") for i in range(1, count + 1)
    ]
    return GroundedAnswer(answer=text, citations=citations, **kwargs)


def test_rejected_lines_are_removed_and_the_rest_renumbered() -> None:
    answer = _answer("- Revenue rose [1].\n- Costs fell 5% [2].\n- Cash grew [3].", 3)
    kept = keep_confirmed_part(answer, frozenset({2}))
    assert kept is not None
    assert "Costs" not in kept.answer
    assert "Cash grew [2]" in kept.answer
    assert [c.citation_index for c in kept.citations] == [1, 2]
    assert kept.answer.endswith(PARTIAL_NOTE)


def test_uncited_numbers_are_removed_too() -> None:
    answer = _answer("In short, costs fell 5%.\n- Revenue rose [1].\n- Costs fell [2].", 2)
    kept = keep_confirmed_part(answer, frozenset({2}))
    assert kept is not None and "5%" not in kept.answer


def test_nothing_is_shown_when_no_confirmed_claim_remains() -> None:
    assert keep_confirmed_part(_answer("Revenue rose 9% [1].", 1), frozenset({1})) is None


def test_not_found_reply_never_carries_citations() -> None:
    tidy = tidy_insufficient(_answer("I couldn't find it [1].", 1, insufficient_evidence=True))
    assert tidy.citations == [] and tidy.answer == "I couldn't find it."
