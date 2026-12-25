"""Work out company and year filters in code, so the first search needs no AI call."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.retrieval.types import SearchFilters

_COMPANIES: dict[str, str] = {
    "AAPL": r"apple|aapl",
    "AMZN": r"amazon|amzn|aws",
    "GOOGL": r"google|alphabet|googl?|youtube",
    "MSFT": r"microsoft|msft|azure",
    "NVDA": r"nvidia|nvda",
}
_YEAR_RANGE = re.compile(r"\b(20\d{2})\s*(?:-|–|—|to|through)\s*(20\d{2})\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:FY\s?)?(20\d{2})\b", re.IGNORECASE)
MAX_COMPANY_SEARCHES = 5


@dataclass(frozen=True, slots=True)
class PlannedSearch:
    text: str
    filters: SearchFilters | None
    top_k: int | None = None


def find_tickers(text: str) -> list[str]:
    return [
        ticker
        for ticker, pattern in _COMPANIES.items()
        if re.search(rf"\b(?:{pattern})\b", text, re.IGNORECASE)
    ]


def find_years(text: str) -> list[int]:
    years: set[int] = {int(year) for year in _YEAR.findall(text)}
    for start, end in _YEAR_RANGE.findall(text):
        if 0 <= int(end) - int(start) <= 10:
            years.update(range(int(start), int(end) + 1))
    return sorted(years)


def plan_searches(query: str, previous: str | None = None) -> list[PlannedSearch]:
    """One search per named company. A follow-up inherits what it leaves out."""
    tickers = find_tickers(query)
    years = find_years(query)
    text = query
    if previous and not tickers:
        # "What about 2023?" needs the topic of the question before it.
        tickers = find_tickers(previous)
        topic = _YEAR.sub("", previous) if years else previous
        text = f"{topic} {query}"
        years = years or find_years(previous)

    fiscal_years = years or None
    if len(tickers) <= 1:
        ticker = tickers[0] if tickers else None
        if ticker is None and fiscal_years is None:
            return [PlannedSearch(text, None)]
        return [PlannedSearch(text, SearchFilters(ticker=ticker, fiscal_years=fiscal_years))]
    return [
        PlannedSearch(text, SearchFilters(ticker=t, fiscal_years=fiscal_years), top_k=3)
        for t in tickers[:MAX_COMPANY_SEARCHES]
    ]
