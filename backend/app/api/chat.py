"""FastAPI routes for chat threads and stubbed streaming."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from app.assistant.router import coverage_lines, route_message
from app.auth.dependencies import CurrentUser, get_access_token, get_current_user
from app.middleware.rate_limit import check_daily_limit, check_rate_limit
from app.chat.messages import extract_last_user_message, text_from_parts
from app.chat.orchestrator import previous_question, run_definition, run_turn
from app.chat.streaming import plain_reply, stream_whole_message
from app.database.chats import (
    create_thread,
    delete_thread,
    find_saved_answer,
    list_threads,
    load_messages,
    require_thread_access,
)
from app.database.documents import get_chunk_context
from app.database.library import LibraryFiling, load_library
from app.database.models import DocumentChunk
from app.database.session import get_session
from app.database.supabase import create_user_client
from app.database.users import ensure_user
from app.retrieval.retriever import DocumentRetriever
from app.schemas.chat import (
    CitationContextChunk,
    CitationContextResponse,
    CreateThreadRequest,
    MessageHistoryResponse,
    ScopePart,
    ScopePayload,
    StreamRequest,
    ThreadListResponse,
    ThreadResponse,
)

router = APIRouter(prefix="/chat", tags=["chat"])


def _selected_filings(
    wanted: list[uuid.UUID], library: list[LibraryFiling] | None
) -> list[LibraryFiling] | None:
    """The filings to search, or None for all of them.

    A selection is never silently widened: if it cannot be honoured, the request fails.
    """
    if not wanted:
        return None
    if library is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Your document selection could not be checked. Please try again.",
        )
    ids = set(wanted)
    selected = [filing for filing in library if filing.id in ids and filing.usable]
    if not selected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The selected documents are no longer available. Please choose again.",
        )
    if len(selected) == sum(filing.usable for filing in library):
        return None
    return selected


async def _library_or_none() -> list[LibraryFiling] | None:
    """The library only improves the reply, so a problem here must not block a question."""
    try:
        return await run_in_threadpool(load_library)
    except Exception:
        logging.getLogger(__name__).exception("Could not load the library")
        return None


def _chunk_role(
    chunk: DocumentChunk,
    anchor: DocumentChunk,
) -> Literal["previous", "anchor", "next"]:
    if chunk.id == anchor.id:
        return "anchor"
    if chunk.chunk_index < anchor.chunk_index:
        return "previous"
    return "next"


def citation_context_response(
    chunks: list[DocumentChunk],
    *,
    anchor_chunk_id: uuid.UUID,
) -> CitationContextResponse:
    anchor = next(chunk for chunk in chunks if chunk.id == anchor_chunk_id)
    document = anchor.document
    return CitationContextResponse(
        anchor_chunk_id=anchor.id,
        document_id=anchor.document_id,
        ticker=document.ticker,
        company_name=document.company_name,
        form=document.form,
        filing_date=document.filing_date,
        source_url=document.source_url,
        chunks=[
            CitationContextChunk(
                chunk_id=chunk.id,
                chunk_index=chunk.chunk_index,
                role=_chunk_role(chunk, anchor),
                text=chunk.text,
                page=chunk.page,
                section=chunk.section,
            )
            for chunk in chunks
        ],
    )


def load_citation_context(
    chunk_id: uuid.UUID,
    radius: int,
) -> CitationContextResponse | None:
    with get_session() as session:
        chunks = get_chunk_context(session, chunk_id, radius)
        if chunks is None:
            return None
        return citation_context_response(chunks, anchor_chunk_id=chunk_id)


@router.get("/threads")
async def get_threads(
    user: CurrentUser = Depends(get_current_user),
    access_token: str = Depends(get_access_token),
) -> ThreadListResponse:
    await ensure_user(user)
    client = await create_user_client(access_token)
    threads = await list_threads(client, user)
    return ThreadListResponse(threads=threads)


@router.post("/threads")
async def post_thread(
    body: CreateThreadRequest,
    user: CurrentUser = Depends(get_current_user),
    access_token: str = Depends(get_access_token),
) -> ThreadResponse:
    await ensure_user(user)
    client = await create_user_client(access_token)
    return await create_thread(client, user, title=body.title)


@router.get("/threads/{thread_id}/messages")
async def get_thread_messages(
    thread_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    access_token: str = Depends(get_access_token),
) -> MessageHistoryResponse:
    await require_thread_access(thread_id, user)
    client = await create_user_client(access_token)
    messages = await load_messages(client, thread_id)
    return MessageHistoryResponse(messages=messages)


@router.get("/citations/{chunk_id}/context")
async def get_citation_context(
    chunk_id: uuid.UUID,
    radius: int = Query(default=1, ge=0, le=3),
    _user: CurrentUser = Depends(get_current_user),
) -> CitationContextResponse:
    context = await run_in_threadpool(load_citation_context, chunk_id, radius)
    if context is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Citation chunk not found",
        )
    return context


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread_route(
    thread_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    access_token: str = Depends(get_access_token),
) -> None:
    await require_thread_access(thread_id, user)
    client = await create_user_client(access_token)
    await delete_thread(client, thread_id)


@router.post("/stream")
async def post_stream(
    body: StreamRequest,
    user: CurrentUser = Depends(get_current_user),
    access_token: str = Depends(get_access_token),
) -> StreamingResponse:
    await ensure_user(user)
    await check_rate_limit(str(user.id))  # 5 req / 60 s sliding window
    thread = await require_thread_access(body.thread_id, user)
    user_message = extract_last_user_message(body.messages)
    client = await create_user_client(access_token)
    # Earlier turns come from the saved thread, not from the browser.
    history = await load_messages(client, body.thread_id)

    question = text_from_parts(user_message.parts)
    library = await _library_or_none()
    selected = _selected_filings(body.document_ids, library)
    document_ids = [f.id for f in selected] if selected is not None else None
    if document_ids is not None:
        scope = ScopePart(data=ScopePayload(document_ids=document_ids))
        user_message = user_message.model_copy(
            update={"parts": [*user_message.parts, scope]}
        )
    if library:
        route = route_message(
            question,
            library,
            previous_question=previous_question(history),
            selected=selected,
        )
        if route.kind == "reply":
            return StreamingResponse(
                stream_whole_message(
                    client=client,
                    thread_id=body.thread_id,
                    user_message=user_message,
                    thread_title=thread.title,
                    message=plain_reply(route.reply),
                ),
                media_type="text/event-stream",
            )
        if route.kind == "definition":
            check_daily_limit()
            return StreamingResponse(
                run_definition(
                    client=client,
                    thread_id=body.thread_id,
                    user_message=user_message,
                    thread_title=thread.title,
                ),
                media_type="text/event-stream",
            )

    if not history and document_ids is None:
        saved = await find_saved_answer(client, question)
        if saved is not None:
            return StreamingResponse(
                stream_whole_message(
                    client=client,
                    thread_id=body.thread_id,
                    user_message=user_message,
                    thread_title=thread.title,
                    message=saved,
                ),
                media_type="text/event-stream",
            )
    check_daily_limit()

    retriever = DocumentRetriever()
    return StreamingResponse(
        run_turn(
            client=client,
            thread_id=body.thread_id,
            user=user,
            user_message=user_message,
            thread_title=thread.title,
            retriever=retriever,
            history=history,
            coverage=coverage_lines(selected or library or []),
            document_ids=document_ids,
        ),
        media_type="text/event-stream",
    )
