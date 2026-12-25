"""Pydantic models shared by retrieval and future agent tools."""

from __future__ import annotations

import re
from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

# Chunks are at most 512 tokens, so these limits are a safety net: normally the agent
# reads every retrieved chunk in full, the same text the grounding judge checks.
MAX_PASSAGE_EXCERPT_CHARS = 6_000
MAX_AGENT_OUTPUT_CHARS = 90_000


_EMPTY_CELLS = re.compile(r"\|(?:\s*\|)+")
_RULE_LINE = re.compile(r"^\s*\|(?:\s*:?-+:?\s*\|)+\s*$")


def compact_tables(text: str) -> str:
    """Shorten the padded tables SEC filings turn into, keeping every value in order.

    "| Net sales | Net sales | $ | 416 | | | |" becomes "| Net sales | $ | 416 |".
    Repeated labels are merged, but repeated numbers are kept: two years can be equal.
    """
    lines = []
    for line in text.splitlines():
        if _RULE_LINE.match(line):
            continue
        if line.count("|") > 2:
            line = _EMPTY_CELLS.sub("|", line)
            cells: list[str] = []
            for cell in line.split("|"):
                same = bool(cells) and cell.strip() == cells[-1].strip()
                if not (same and not re.search(r"\d", cell)):
                    cells.append(cell)
            line = "|".join(cells)
        lines.append(line)
    return "\n".join(lines)


class SearchFilters(BaseModel):
    ticker: str | None = None
    fiscal_years: list[int] | None = None
    form: str | None = None
    # Documents the user picked. None means the whole library.
    document_ids: list[UUID] | None = None


class RankedChunkHit(BaseModel):
    chunk_id: UUID
    rank: int
    score: float | None = None


class RetrievedPassage(BaseModel):
    chunk_id: UUID
    document_id: UUID
    chunk_index: int
    text: str
    page: str | None
    section: str | None
    fusion_score: float
    ticker: str
    company_name: str | None
    form: str
    filing_date: date
    fiscal_year: int | None
    accession_number: str
    neighbors: list[RetrievedPassage] = Field(default_factory=list)


def _format_one_passage(passage: RetrievedPassage, *, include_neighbors: bool) -> str:
    year = passage.fiscal_year or passage.filing_date.year
    page = f" p.{passage.page}" if passage.page else ""
    section = f" ({passage.section})" if passage.section else ""
    excerpt = compact_tables(passage.text.strip())
    if len(excerpt) > MAX_PASSAGE_EXCERPT_CHARS:
        excerpt = excerpt[:MAX_PASSAGE_EXCERPT_CHARS] + "..."
    header = (
        f"{passage.ticker} {passage.form} FY{year}{page}{section} "
        f"[{passage.chunk_id}]: {excerpt}"
    )
    lines = [header]
    if include_neighbors:
        for neighbor in passage.neighbors:
            neighbor_excerpt = compact_tables(neighbor.text.strip())
            if len(neighbor_excerpt) > MAX_PASSAGE_EXCERPT_CHARS:
                neighbor_excerpt = neighbor_excerpt[:MAX_PASSAGE_EXCERPT_CHARS] + "..."
            lines.append(
                f"  neighbor idx={neighbor.chunk_index} [{neighbor.chunk_id}]: {neighbor_excerpt}"
            )
    return "\n".join(lines)


def format_passages_for_agent(passages: list[RetrievedPassage]) -> str:
    """Bounded, grep-style text for PydanticAI tool responses."""
    if not passages:
        return "No matching passages found in the filing corpus."

    blocks = [_format_one_passage(p, include_neighbors=True) for p in passages]
    output = "\n\n".join(blocks)
    if len(output) > MAX_AGENT_OUTPUT_CHARS:
        output = (
            output[:MAX_AGENT_OUTPUT_CHARS]
            + f"\n... truncated to {len(passages)} passages."
        )
    return output
