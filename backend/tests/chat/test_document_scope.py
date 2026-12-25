"""A selection must hold everywhere: search, the AI's own searches, replies and history."""

import uuid
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.chat import _selected_filings
from app.assistant.query_plan import plan_searches
from app.assistant.router import route_message
from app.assistant.tools import _search_sync
from app.chat.messages import row_to_ui_message, ui_message_to_insert
from app.database.chats import find_saved_answer
from app.database.library import LibraryFiling
from app.retrieval.queries import build_full_text_search_sql, build_semantic_search_sql
from app.retrieval.types import SearchFilters
from app.schemas.chat import ScopePart, ScopePayload, TextPart, UIMessage


def _filing(ticker: str, year: int, status: str = "ready") -> LibraryFiling:
    return LibraryFiling(
        id=uuid.uuid4(), ticker=ticker, company_name=ticker, form="10-K", fiscal_year=year,
        filing_date=date(year, 12, 1), source_url="x", status=status,
    )


APPLE = [_filing("AAPL", y) for y in (2023, 2024, 2025)]
AMAZON = [_filing("AMZN", y) for y in (2021, 2024, 2025)]
LIBRARY = [*APPLE, *AMAZON, _filing("NVDA", 2025, "not_loaded")]


def test_both_searches_are_limited_in_sql() -> None:
    filters = SearchFilters(document_ids=[uuid.uuid4()])
    for sql in (build_semantic_search_sql(filters), build_full_text_search_sql(filters)):
        assert "dc.document_id = ANY(CAST(:document_ids AS uuid[]))" in sql


def test_empty_selection_matches_nothing_rather_than_everything() -> None:
    assert "document_id = ANY" in build_semantic_search_sql(SearchFilters(document_ids=[]))


@pytest.mark.parametrize(
    "question", ["What was Apple's revenue in 2024?", "What are the main risks?", "Compare Apple and Amazon"]
)
@pytest.mark.parametrize("size", [1, 3, 6])
def test_every_planned_search_stays_inside_the_selection(question: str, size: int) -> None:
    ids = [f.id for f in [*APPLE, *AMAZON][:size]]
    for search in plan_searches(question, None, ids):
        assert search.filters is not None and search.filters.document_ids
        assert set(search.filters.document_ids) <= set(ids)


def test_small_selection_searches_each_document() -> None:
    ids = [f.id for f in APPLE]
    searches = plan_searches("How did revenue change?", None, ids)
    assert [s.filters.document_ids for s in searches] == [[i] for i in ids]


def test_the_ai_cannot_search_outside_the_selection() -> None:
    ids = [APPLE[0].id]
    deps = SimpleNamespace(retriever=MagicMock(), document_ids=ids)
    _search_sync(deps, "AWS revenue", ticker="AMZN", form=None, fiscal_years="2024")
    assert deps.retriever.search.call_args.kwargs["filters"].document_ids == ids


def test_company_outside_the_selection_is_explained() -> None:
    route = route_message("What was AWS revenue in 2024?", LIBRARY, selected=APPLE)
    assert route.kind == "reply"
    assert "Amazon isn't in your selected documents" in route.reply


def test_year_outside_the_selection_is_explained() -> None:
    route = route_message("What was Amazon's revenue in 2024?", LIBRARY, selected=AMAZON[:1])
    assert route.kind == "reply"
    assert "2024 isn't in your selected documents" in route.reply


def test_question_inside_the_selection_uses_the_pipeline() -> None:
    assert route_message("Apple revenue in 2024?", LIBRARY, selected=APPLE).kind == "filings"


def test_selection_rules() -> None:
    assert _selected_filings([], LIBRARY) is None
    assert _selected_filings([f.id for f in LIBRARY if f.usable], LIBRARY) is None
    assert _selected_filings([APPLE[0].id, uuid.uuid4()], LIBRARY) == [APPLE[0]]


@pytest.mark.parametrize(("ids", "library", "code"), [
    ([uuid.uuid4()], LIBRARY, 422), ([APPLE[0].id], None, 503), ([LIBRARY[-1].id], LIBRARY, 422),
])
def test_selection_is_never_silently_widened(ids, library, code: int) -> None:
    with pytest.raises(HTTPException) as error:
        _selected_filings(ids, library)
    assert error.value.status_code == code


def test_selection_is_saved_with_the_question() -> None:
    scope = ScopePart(data=ScopePayload(document_ids=[APPLE[0].id]))
    message = UIMessage(role="user", parts=[TextPart(text="Q"), scope])
    row = ui_message_to_insert(message, thread_id=uuid.uuid4(), sequence=0)
    assert row["content"] == "Q"
    assert row_to_ui_message(row).parts[1] == scope


async def test_limited_answers_are_not_reused_for_the_whole_library() -> None:
    table = MagicMock()
    for name in ("select", "eq", "order", "limit"):
        getattr(table, name).return_value = table
    table.execute = AsyncMock(
        return_value=SimpleNamespace(data=[{"thread_id": "t", "parts": [{"type": "data-scope"}]}])
    )
    client = MagicMock()
    client.table.return_value = table
    assert await find_saved_answer(client, "Q") is None
