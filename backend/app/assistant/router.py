"""Decide what kind of message this is before starting the search pipeline.

Everything here runs in code, without an AI call. The rule that keeps the product honest:
only greetings, questions about the library, and definitions skip the citation check.
Anything about what a company did or reported goes through the full pipeline.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.assistant.query_plan import find_tickers, find_years
from app.database.library import LibraryFiling

Kind = Literal["reply", "definition", "filings"]

_GREETING = re.compile(
    r"^(hi+|hello+|hey+|namaste|good (morning|afternoon|evening)|yo)( there)?[\s!.,]*$", re.I
)
_THANKS = re.compile(r"^(thanks?( you)?( so much| a lot)?|thx|ok(ay)?|great|cool|bye)[\s!.,]*$", re.I)
_ABOUT = re.compile(
    r"\b(what (can|do) you do|who are you|how (do|does) (you|this|it) work|"
    r"what is (this|docintel(ai)?)|help me get started)\b|^help[\s?!.]*$",
    re.I,
)
_LIBRARY = re.compile(
    r"\b(what|which|list|show)\b.{0,40}\b(documents?|filings?|companies|files|data|years|10-?ks?)\b"
    r".{0,40}\b(you (have|cover|know)|do you|are (there|available|loaded|covered|ingested|here)|"
    r"available|loaded|covered|ingested|can i ask)\b"
    r"|^(list|show)( me)?( all)?( the)?( available| loaded)? (documents|filings|companies)[\s?.!]*$",
    re.I,
)
_DEFINITION = re.compile(
    r"^(please )?(what (is|are|does)|define|explain|what's|meaning of|difference between|"
    r"what is the (difference|meaning))\b",
    re.I,
)
_SPECIFIC = re.compile(
    r"\b(the|this|that|their|its|his|her|it|they|these|those|company|companies|filings?|"
    r"highest|lowest|total|latest|last|current|revenues?|10-?ks?)\b",
    re.I,
)
_OTHER_COMPANIES = (
    "Tesla", "Meta", "Facebook", "Netflix", "Intel", "AMD", "IBM", "Oracle", "Salesforce",
    "Adobe", "Cisco", "Qualcomm", "Broadcom", "TSMC", "Samsung", "Uber", "Airbnb", "PayPal",
    "Visa", "Mastercard", "JPMorgan", "Goldman Sachs", "Berkshire", "Walmart", "Costco",
    "Disney", "Boeing", "Ford", "Pfizer", "Nike", "Starbucks", "Infosys", "TCS", "Wipro",
    "Reliance", "Palantir", "Snowflake", "OpenAI", "Anthropic", "Spotify", "Coca-Cola",
)  # fmt: skip
_COMPANY_LABELS = {
    "AAPL": "Apple", "AMZN": "Amazon", "GOOGL": "Alphabet (Google)",
    "MSFT": "Microsoft", "NVDA": "NVIDIA",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Route:
    kind: Kind
    reply: str = ""


def _label(filing: LibraryFiling) -> str:
    return _COMPANY_LABELS.get(filing.ticker, filing.company_name)


def _year_text(years: Sequence[int]) -> str:
    ordered = sorted(set(years))
    if len(ordered) > 1 and ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{ordered[0]}–{ordered[-1]}"
    return ", ".join(map(str, ordered))


def coverage_lines(library: Sequence[LibraryFiling]) -> str:
    years: dict[str, list[int]] = defaultdict(list)
    for filing in library:
        if filing.usable:
            years[_label(filing)].append(filing.fiscal_year)
    return "\n".join(f"- **{name}**: {_year_text(found)}" for name, found in years.items())


def _library_reply(library: Sequence[LibraryFiling]) -> str:
    return (
        "I can answer from these annual reports (10-K filings), by fiscal year:\n\n"
        f"{coverage_lines(library)}\n\n"
        "The Library page links to each original filing."
    )


def _missing_reply(query: str, library: Sequence[LibraryFiling]) -> str | None:
    """A helpful answer when the question is about something that is not loaded."""
    tickers = find_tickers(query)
    if not tickers:
        # Names are matched case-sensitively: "Meta" is a company, "visa" may not be.
        named = [n for n in _OTHER_COMPANIES if re.search(rf"\b{re.escape(n)}\b", query)]
        if named:
            return (
                f"I don't have {' or '.join(named)} filings, so I can't give you a reliable "
                f"answer on that. What I do have:\n\n{coverage_lines(library)}\n\n"
                "Would one of these help instead?"
            )
        return None

    wanted = set(find_years(query))
    for ticker in tickers:
        filings = [f for f in library if f.ticker == ticker]
        usable = {f.fiscal_year for f in filings if f.usable}
        name = _label(filings[0]) if filings else _COMPANY_LABELS.get(ticker, ticker)
        if not usable:
            return (
                f"The {name} filings aren't loaded yet, so I can't answer that reliably. "
                f"You can ask about:\n\n{coverage_lines(library)}"
            )
        # Annual reports restate earlier years, so a year next to a loaded one may still be
        # answerable. Only refuse when nothing loaded is close.
        if wanted and not any(w <= u <= w + 2 for w in wanted for u in usable):
            return (
                f"I don't have a {name} filing for {_year_text(sorted(wanted))}. "
                f"For {name}, I have fiscal {_year_text(sorted(usable))}. "
                "Which of those would you like to look at?"
            )
    return None


def _outside_selection_reply(query: str, selected: Sequence[LibraryFiling]) -> str | None:
    """Say so when the question is about a filing the user has not selected."""
    chosen = f"You're searching only:\n\n{coverage_lines(selected)}"
    wanted_years = set(find_years(query))
    outside: list[str] = []
    for ticker in find_tickers(query):
        name = _COMPANY_LABELS.get(ticker, ticker)
        years = {f.fiscal_year for f in selected if f.ticker == ticker}
        if not years:
            outside.append(name)
        elif wanted_years and not any(w <= y <= w + 2 for w in wanted_years for y in years):
            return (
                f"The {name} filing for {_year_text(sorted(wanted_years))} isn't in your "
                f"selected documents. {chosen}"
            )
    if outside:
        verb = "isn't" if len(outside) == 1 else "aren't"
        return f"{' and '.join(outside)} {verb} in your selected documents. {chosen}"
    return None


def route_message(
    query: str, library: Sequence[LibraryFiling], *, previous_question: str | None = None,
    selected: Sequence[LibraryFiling] | None = None,
) -> Route:
    text = " ".join(query.split())
    if _GREETING.match(text):
        return Route(
            "reply",
            "Hello! I answer questions about company annual reports and show you the exact "
            "passage behind each fact. Try asking *“What was AWS's operating income in "
            "2024?”*, or ask which filings I have.",
        )
    if _THANKS.match(text):
        return Route("reply", "Happy to help. Ask me anything else about the filings.")
    if _LIBRARY.search(text) and not find_tickers(text):
        reply = _library_reply(library)
        if selected is not None:
            reply += f"\n\nThis chat is set to search only:\n\n{coverage_lines(selected)}"
        return Route("reply", reply)
    if _ABOUT.search(text) and not find_tickers(text):
        return Route(
            "reply",
            "I read company annual reports (10-K filings) and answer questions about them. "
            "I search the filings, write an answer with numbered citations, then check each "
            "citation against the source. If I can't confirm something, I say so.\n\n"
            f"Right now I have:\n\n{coverage_lines(library)}",
        )
    missing = _missing_reply(text, library)
    if missing is None and selected is not None:
        missing = _outside_selection_reply(text, selected)
    if missing is not None:
        return Route("reply", missing)
    if (
        # After a question about a loaded company, "What is operating margin?" may mean that
        # company's figure, so it stays in the checked pipeline.
        not (previous_question and find_tickers(previous_question))
        and _DEFINITION.match(text)
        and len(text.split()) <= 14
        and not find_tickers(text)
        and not find_years(text)
        and not _SPECIFIC.search(re.sub(r"^what is the (difference|meaning)", "", text, flags=re.I))
    ):
        return Route("definition")
    return Route("filings")
