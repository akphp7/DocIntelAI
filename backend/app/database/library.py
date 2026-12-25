"""What the assistant can answer from: every filing and how ready it is."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import DocumentChunk, SourceDocument
from app.database.session import get_session

FilingStatus = Literal["ready", "adding", "not_loaded"]

# A real 10-K gives a few hundred chunks. A handful means loading never really started.
MIN_CHUNKS = 50
CACHE_SECONDS = 60

_cache: tuple[float, list[LibraryFiling]] | None = None


@dataclass(frozen=True, slots=True)
class LibraryFiling:
    id: UUID
    ticker: str
    company_name: str
    form: str
    fiscal_year: int
    filing_date: date
    source_url: str
    status: FilingStatus

    @property
    def usable(self) -> bool:
        return self.status != "not_loaded"


def filing_status(chunks: int, vectors: int) -> FilingStatus:
    """ready: text and vectors. adding: keyword search works, vectors still arriving."""
    if chunks < MIN_CHUNKS:
        return "not_loaded"
    return "ready" if vectors >= chunks else "adding"


def _query(session: Session) -> list[LibraryFiling]:
    counts = (
        select(
            DocumentChunk.document_id,
            func.count().label("chunks"),
            func.count(DocumentChunk.embedding).label("vectors"),
        )
        .group_by(DocumentChunk.document_id)
        .subquery()
    )
    rows = session.execute(
        select(
            SourceDocument.id,
            SourceDocument.ticker,
            SourceDocument.company_name,
            SourceDocument.form,
            SourceDocument.fiscal_year,
            SourceDocument.filing_date,
            SourceDocument.source_url,
            func.coalesce(counts.c.chunks, 0).label("chunks"),
            func.coalesce(counts.c.vectors, 0).label("vectors"),
        )
        .outerjoin(counts, counts.c.document_id == SourceDocument.id)
        .order_by(SourceDocument.ticker, SourceDocument.fiscal_year.desc())
    ).all()
    return [
        LibraryFiling(
            id=row.id,
            ticker=row.ticker,
            company_name=row.company_name or row.ticker,
            form=row.form,
            fiscal_year=row.fiscal_year or row.filing_date.year,
            filing_date=row.filing_date,
            source_url=row.source_url,
            status=filing_status(row.chunks, row.vectors),
        )
        for row in rows
    ]


def load_library() -> list[LibraryFiling]:
    """All filings. Cached for a minute because it is read on every question."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < CACHE_SECONDS:
        return _cache[1]
    with get_session() as session:
        filings = _query(session)
    _cache = (now, filings)
    return filings
