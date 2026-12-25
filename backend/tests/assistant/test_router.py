import uuid
from datetime import date

import pytest

from app.assistant.router import route_message
from app.database.library import LibraryFiling, filing_status


def _filing(ticker: str, year: int, status: str = "ready") -> LibraryFiling:
    return LibraryFiling(
        id=uuid.uuid4(), ticker=ticker, company_name=ticker, form="10-K", fiscal_year=year,
        filing_date=date(year, 12, 1), source_url="x", status=status,
    )


LIBRARY = [_filing(t, y) for t in ("AAPL", "AMZN", "GOOGL", "NVDA") for y in range(2021, 2026)]
LIBRARY += [_filing("MSFT", 2025, "not_loaded")]


@pytest.mark.parametrize(
    "text",
    [
        "What were Google Cloud's revenues and operating income in fiscal 2024?",
        "How did Amazon describe AWS revenue growth in its 2024 10-K?",
        "What antitrust proceedings does Alphabet disclose in its 2024 10-K?",
        "What were Amazon's operating cash flow and free cash flow in 2024?",
        "What is Apple's gross margin?",
        "What is the total revenue?",
        "What are their main risks?",
        "Which company has the highest revenue?",
        "What is the latest net income in 2024?",
        "How do major tech companies describe AI as a risk?",
        "What was Apple's revenue in 2020?",
        "hi, what was AWS revenue in 2024?",
        "Which companies mention supply constraints?",
    ],
)
def test_company_questions_always_use_the_checked_pipeline(text: str) -> None:
    assert route_message(text, LIBRARY).kind == "filings"


@pytest.mark.parametrize("text", ["hi", "Hello!", "thanks", "What can you do?", "help"])
def test_small_talk_gets_a_direct_reply(text: str) -> None:
    assert route_message(text, LIBRARY).kind == "reply"


@pytest.mark.parametrize(
    "text",
    [
        "Which documents do you have?",
        "what filings are available",
        "What companies are loaded?",
        "list all documents",
        "Which companies can I ask about?",
    ],
)
def test_library_questions_list_only_loaded_filings(text: str) -> None:
    route = route_message(text, LIBRARY)
    assert route.kind == "reply"
    assert "**Apple**: 2021–2025" in route.reply
    assert "Microsoft" not in route.reply


@pytest.mark.parametrize(
    "text",
    ["What is operating margin?", "Define free cash flow", "What does EBITDA mean?",
     "What is the difference between gross margin and operating margin?"],
)
def test_terms_are_explained(text: str) -> None:
    assert route_message(text, LIBRARY).kind == "definition"


def test_definition_style_follow_up_uses_the_filings() -> None:
    text = "What is operating margin?"
    after_company = route_message(text, LIBRARY, previous_question="AWS sales in 2024?")
    assert after_company.kind == "filings"
    after_other = route_message(text, LIBRARY, previous_question="What was Tesla's revenue?")
    assert after_other.kind == "definition"


def test_company_that_is_not_in_the_library() -> None:
    route = route_message("What was Tesla's revenue in 2024?", LIBRARY)
    assert route.kind == "reply"
    assert "Tesla" in route.reply and "Amazon" in route.reply


def test_known_company_that_is_not_loaded_yet() -> None:
    route = route_message("What was Microsoft's revenue in 2025?", LIBRARY)
    assert route.kind == "reply"
    assert "aren't loaded" in route.reply


def test_year_outside_the_library() -> None:
    route = route_message("What was Apple's revenue in 2012?", LIBRARY)
    assert route.kind == "reply"
    assert "2021–2025" in route.reply


@pytest.mark.parametrize(
    ("chunks", "vectors", "expected"),
    [(1, 1, "not_loaded"), (271, 1, "adding"), (271, 271, "ready"), (0, 0, "not_loaded")],
)
def test_filing_status(chunks: int, vectors: int, expected: str) -> None:
    assert filing_status(chunks, vectors) == expected
