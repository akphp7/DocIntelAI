import uuid
from datetime import date

import pytest

from app.assistant.deps import TurnRegistry
from app.assistant.outputs import Citation, GroundedAnswer
from app.grounding import validator as v
from app.retrieval.types import RetrievedPassage


def _setup(excerpt: str) -> tuple[GroundedAnswer, TurnRegistry]:
    passage = RetrievedPassage(
        chunk_id=uuid.uuid4(), document_id=uuid.uuid4(), chunk_index=0,
        text="Azure revenue  increased 29%.", page=None, section=None, fusion_score=0.1,
        ticker="MSFT", company_name=None, form="10-K", filing_date=date(2024, 7, 30),
        fiscal_year=2024, accession_number="x",
    )
    registry = TurnRegistry()
    registry.register(passage)
    citation = Citation(citation_index=1, chunk_id=passage.chunk_id, excerpt=excerpt)
    return GroundedAnswer(answer="Azure grew [1].", citations=[citation]), registry


class FlakyJudge:
    def __init__(self, failures: int) -> None:
        self.failures = failures

    async def judge(self, cases):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("429")
        return [v.CitationGroundingDecision(citation_index=1, supported=True, reason="ok")]


def test_invented_quote_is_replaced_with_filing_text() -> None:
    answer, registry = _setup("Azure doubled.")
    assert v.repair_excerpts(answer, registry).citations[0].excerpt.startswith("Azure revenue")


def test_real_quote_is_kept() -> None:
    answer, registry = _setup("azure revenue increased 29%")
    assert v.repair_excerpts(answer, registry) == answer


@pytest.mark.parametrize(("failures", "ok"), [(1, True), (9, False)])
async def test_judge_errors_are_retried_then_reported_as_unavailable(
    monkeypatch, failures: int, ok: bool
) -> None:
    monkeypatch.setattr(v, "JUDGE_RETRY_DELAYS", (0.0, 0.0))
    answer, registry = _setup("Azure revenue increased 29%.")
    result = await v.GroundingValidator(FlakyJudge(failures)).validate(answer, registry)
    assert result.ok is ok
    assert result.unavailable is (not ok)
