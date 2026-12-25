"""Work out company and year filters in code, so the first search needs no AI call."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from app.retrieval.types import SearchFilters

_COMPANIES: dict[str, str] = {
    "AAPL": r"apple|aapl",
    "AMZN": r"amazon|amzn|aws",
    "GOOGL": r"google cloud|google|alphabet|googl?|youtube",
    "MSFT": r"microsoft|msft|azure",
    "NVDA": r"nvidia|nvda",
}
_YEAR_RANGE = re.compile(r"\b(20\d{2})\s*(?:-|–|—|to|through)\s*(20\d{2})\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:FY\s?)?(20\d{2})\b", re.IGNORECASE)
MAX_COMPANY_SEARCHES = 5
# Searches run one after another, so keep a comparison to a few of them.
MAX_SPLIT_SEARCHES = 4
_METRICS = re.compile(
    r"\b(operating income|operating margins?|gross margins?|net income|net sales|"
    r"operating cash flow|free cash flow|research and development|r&d|"
    r"capital expenditures?|capex|revenues?|sales|profits?|headcount|employees)\b",
    re.IGNORECASE,
)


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


def _without_other_companies(text: str, ticker: str) -> str:
    """Searching Google's filing for "AWS" finds the wrong passages, so drop such words."""
    others = "|".join(pattern for t, pattern in _COMPANIES.items() if t != ticker)
    return " ".join(re.sub(rf"\b(?:{others})\b", " ", text, flags=re.IGNORECASE).split())


def find_metrics(text: str) -> list[str]:
    return list(dict.fromkeys(match.lower() for match in _METRICS.findall(text)))


def _split_comparison(
    text: str, tickers: list[str], fiscal_years: list[int] | None
) -> list[PlannedSearch]:
    """One short search per company and measure.

    "Compare AWS and Google Cloud: revenue and operating income" is four questions. A
    single long search finds whichever table matches most words and misses the others.
    """
    metrics = find_metrics(text)
    if len(metrics) < 2 or len(tickers) * len(metrics) > MAX_SPLIT_SEARCHES:
        return []
    searches = []
    for ticker in tickers:
        named = re.search(rf"\b(?:{_COMPANIES[ticker]})\b", text, re.IGNORECASE)
        subject = named.group(0) if named else ticker
        searches += [
            PlannedSearch(
                " ".join([subject, metric, *map(str, fiscal_years or [])]),
                SearchFilters(ticker=ticker, fiscal_years=fiscal_years),
                top_k=2,
            )
            for metric in metrics
        ]
    return searches


def find_years(text: str) -> list[int]:
    years: set[int] = {int(year) for year in _YEAR.findall(text)}
    for start, end in _YEAR_RANGE.findall(text):
        if 0 <= int(end) - int(start) <= 10:
            years.update(range(int(start), int(end) + 1))
    return sorted(years)


def plan_searches(
    query: str,
    previous: str | None = None,
    document_ids: Sequence[UUID] | None = None,
) -> list[PlannedSearch]:
    """One search per named company. A follow-up inherits what it leaves out.

    With a small selection and no company named, each chosen document gets its own search,
    so one long filing cannot take every place in the results.
    """
    searches = _plan(query, previous)
    if document_ids is None:
        return searches
    if (
        len(searches) == 1
        and 1 < len(document_ids) <= MAX_COMPANY_SEARCHES
        and (searches[0].filters is None or searches[0].filters.ticker is None)
    ):
        return [
            PlannedSearch(searches[0].text, SearchFilters(document_ids=[document_id]), top_k=3)
            for document_id in document_ids
        ]
    return [
        PlannedSearch(
            search.text,
            (search.filters or SearchFilters()).model_copy(
                update={"document_ids": list(document_ids)}
            ),
            search.top_k,
        )
        for search in searches
    ]


def _plan(query: str, previous: str | None) -> list[PlannedSearch]:
    tickers = find_tickers(query)
    years = find_years(query)
    text = query
    if previous and not tickers:
        # "What about 2023?" needs the topic of the question before it.
        tickers = find_tickers(previous)
        topic = _YEAR.sub("", previous) if years else previous
        text = f"{topic} {query}"
        years = years or find_years(previous)

    elif previous and not years and set(tickers) & set(find_tickers(previous)):
        # "What reasons did Amazon give?" after a 2024 question still means 2024.
        years = find_years(previous)

    fiscal_years = years or None
    if len(tickers) <= 1:
        ticker = tickers[0] if tickers else None
        if ticker is None and fiscal_years is None:
            return [PlannedSearch(text, None)]
        return [PlannedSearch(text, SearchFilters(ticker=ticker, fiscal_years=fiscal_years))]
    split = _split_comparison(text, tickers, fiscal_years)
    whole = [
        PlannedSearch(
            _without_other_companies(text, t),
            SearchFilters(ticker=t, fiscal_years=fiscal_years),
            top_k=(4 if split else 6) if len(tickers) <= 3 else 3,
        )
        for t in tickers[:MAX_COMPANY_SEARCHES]
    ]
    return whole + split
