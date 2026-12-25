import asyncio
import uuid
from datetime import date

from app.assistant.deps import TurnRegistry
from app.assistant.outputs import Citation, GroundedAnswer
from app.grounding.validator import (
    CitationGroundingCase,
    CitationGroundingDecision,
    GroundingValidator,
    fix_uuid_citations,
    prune_unreferenced_citations,
    reindex_citations,
)
from app.retrieval.types import compact_tables, RetrievedPassage


def _passage(text: str = "Services revenue grew 12% year over year.") -> RetrievedPassage:
    chunk_id = uuid.uuid4()
    return RetrievedPassage(
        chunk_id=chunk_id,
        document_id=uuid.uuid4(),
        chunk_index=0,
        text=text,
        page="10",
        section="Item 7",
        fusion_score=0.8,
        ticker="AAPL",
        company_name="Apple Inc.",
        form="10-K",
        filing_date=date(2024, 10, 31),
        fiscal_year=2024,
        accession_number="0000320193-24-000123",
    )


class FakeGroundingJudge:
    def __init__(self, *, supported: bool = True, fail: bool = False) -> None:
        self.supported = supported
        self.fail = fail
        self.calls: list[list[CitationGroundingCase]] = []

    async def judge(
        self,
        cases: list[CitationGroundingCase],
    ) -> list[CitationGroundingDecision]:
        self.calls.append(cases)
        if self.fail:
            raise RuntimeError("judge unavailable")
        return [
            CitationGroundingDecision(
                citation_index=case.citation_index,
                supported=self.supported,
                reason="supported" if self.supported else "unsupported",
            )
            for case in cases
        ]


def _validate(
    answer: GroundedAnswer,
    registry: TurnRegistry,
    *,
    judge: FakeGroundingJudge | None = None,
):
    return asyncio.run(
        GroundingValidator(judge=judge or FakeGroundingJudge()).validate(
            answer,
            registry,
        )
    )


def test_valid_grounded_answer_passes() -> None:
    passage = _passage()
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Services revenue grew [1].",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Services revenue grew 12% year over year.",
            )
        ],
    )
    result = _validate(answer, registry)
    assert result.ok


def test_insufficient_evidence_requires_empty_citations() -> None:
    registry = TurnRegistry()
    answer = GroundedAnswer(
        answer="The corpus does not contain enough evidence to answer.",
        citations=[],
        insufficient_evidence=True,
    )
    result = _validate(answer, registry)
    assert result.ok


def test_insufficient_evidence_rejects_citations() -> None:
    passage = _passage()
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Not enough evidence.",
        citations=[
            Citation(citation_index=1, chunk_id=passage.chunk_id, excerpt="x"),
        ],
        insufficient_evidence=True,
    )
    result = _validate(answer, registry)
    assert not result.ok


def test_unknown_chunk_id_fails() -> None:
    passage = _passage("Registered chunk text for another id.")
    registry = TurnRegistry()
    registry.register(passage)
    unknown_id = uuid.uuid4()
    answer = GroundedAnswer(
        answer="Claim [1].",
        citations=[
            Citation(citation_index=1, chunk_id=unknown_id, excerpt="Claim"),
        ],
    )
    judge = FakeGroundingJudge()
    result = _validate(answer, registry, judge=judge)
    assert not result.ok
    assert "not retrieved" in (result.error or "")
    assert judge.calls == []


def test_unsupported_claim_fails() -> None:
    passage = _passage()
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Claim [1].",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Fabricated quote not in chunk.",
            )
        ],
    )
    result = _validate(answer, registry, judge=FakeGroundingJudge(supported=False))
    assert not result.ok
    assert "not supported" in (result.error or "")


def test_table_claim_passes_when_judge_finds_support() -> None:
    passage = _passage(
        "| Services (3) |  |  | 68,425 | 68,425 |\n"
        "| Total net sales | Total net sales | $ | 365,817 |"
    )
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Services revenue was about $68.4 billion [1].",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Services revenue was about $68.4 billion.",
            )
        ],
    )
    judge = FakeGroundingJudge(supported=True)

    result = _validate(answer, registry, judge=judge)

    assert result.ok
    assert len(judge.calls) == 1
    assert judge.calls[0][0].answer == answer.answer
    assert judge.calls[0][0].source_text == compact_tables(passage.text)


def test_judge_error_fails_closed() -> None:
    passage = _passage()
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Services revenue grew [1].",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Services revenue grew 12% year over year.",
            )
        ],
    )

    result = _validate(answer, registry, judge=FakeGroundingJudge(fail=True))

    assert not result.ok
    assert "Grounding judge failed" in (result.error or "")


def test_missing_marker_fails() -> None:
    passage = _passage()
    registry = TurnRegistry()
    registry.register(passage)
    answer = GroundedAnswer(
        answer="Services revenue grew without marker.",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Services revenue grew 12% year over year.",
            )
        ],
    )
    result = _validate(answer, registry)
    assert not result.ok


def test_empty_citations_on_normal_answer_fails() -> None:
    registry = TurnRegistry()
    registry.register(_passage())
    answer = GroundedAnswer(answer="No citations here.")
    result = _validate(answer, registry)
    assert not result.ok


def test_prune_unreferenced_citations_removes_extra_metadata() -> None:
    passage = _passage()
    extra_passage = _passage("Mac revenue declined.")
    registry = TurnRegistry()
    registry.register(passage)
    registry.register(extra_passage)
    answer = GroundedAnswer(
        answer="Services revenue grew [1].",
        citations=[
            Citation(
                citation_index=1,
                chunk_id=passage.chunk_id,
                excerpt="Services revenue grew 12% year over year.",
            ),
            Citation(
                citation_index=2,
                chunk_id=extra_passage.chunk_id,
                excerpt="Mac revenue declined.",
            ),
        ],
    )

    pruned = prune_unreferenced_citations(answer)

    assert [citation.citation_index for citation in pruned.citations] == [1]
    assert _validate(pruned, registry).ok


def test_fix_uuid_citations_handles_comma_separated_and_unmapped_uuids() -> None:
    p1 = _passage("Cloud revenue reached $33.1B in 2023.")
    p2 = _passage("Cloud revenue reached $43.2B in 2024.")
    unmapped = uuid.uuid4()
    answer = GroundedAnswer(
        answer=(
            f"Revenue grew [{p1.chunk_id}, {p2.chunk_id}]. "
            f"Operating income improved [1]. "
            f"Extra unmapped ref [{unmapped}]."
        ),
        citations=[
            Citation(
                citation_index=1,
                chunk_id=p1.chunk_id,
                excerpt="Cloud revenue reached $33.1B in 2023.",
            ),
            Citation(
                citation_index=2,
                chunk_id=p2.chunk_id,
                excerpt="Cloud revenue reached $43.2B in 2024.",
            ),
        ],
    )

    fixed = reindex_citations(fix_uuid_citations(answer))

    assert fixed.answer == (
        "Revenue grew [1][2]. Operating income improved [1]. Extra unmapped ref."
    )
    assert [c.citation_index for c in fixed.citations] == [1, 2]


def test_fix_uuid_citations_splits_comma_separated_integers() -> None:
    p1 = _passage("First passage.")
    p2 = _passage("Second passage.")
    answer = GroundedAnswer(
        answer="Both filings confirm this [1, 2].",
        citations=[
            Citation(citation_index=1, chunk_id=p1.chunk_id, excerpt="First passage."),
            Citation(citation_index=2, chunk_id=p2.chunk_id, excerpt="Second passage."),
        ],
    )

    fixed = fix_uuid_citations(answer)

    assert fixed.answer == "Both filings confirm this [1][2]."
