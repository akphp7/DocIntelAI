"""Coordinates one chat turn: agent → validate → stream → persist."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence

from supabase import AsyncClient

from app.assistant.agent import answer_question
from app.assistant.definitions import explain_term
from app.assistant.deps import DocumentAgentDeps, TurnRegistry
from app.assistant.outputs import GroundedAnswer
from app.auth.dependencies import CurrentUser
from app.chat.messages import text_from_parts
from app.chat.streaming import (
    SERVICE_BUSY_MESSAGE,
    stream_grounded_turn_and_persist,
    stream_error,
    plain_reply,
    stream_status,
    stream_whole_message,
)
from app.grounding.validator import (
    GroundingValidator,
    ValidationResult,
    fix_uuid_citations,
    keep_confirmed_part,
    prune_unreferenced_citations,
    reindex_citations,
    repair_excerpts,
    tidy_insufficient,
)
from app.retrieval.retriever import DocumentRetriever
from app.schemas.chat import UIMessage

log = logging.getLogger(__name__)

HISTORY_MESSAGES = 6
HISTORY_CHARS_PER_MESSAGE = 1_200


def query_with_history(query: str, history: Sequence[UIMessage]) -> str:
    """Prefix recent turns so follow-ups like "what about 2023?" can be understood."""
    lines = []
    for message in history[-HISTORY_MESSAGES:]:
        text = text_from_parts(message.parts).strip()
        if text:
            speaker = "Analyst" if message.role == "user" else "Assistant"
            lines.append(f"{speaker}: {text[:HISTORY_CHARS_PER_MESSAGE]}")
    if not lines:
        return query
    return (
        "Earlier conversation (context only, not evidence):\n"
        + "\n".join(lines)
        + f"\n\nCurrent question: {query}"
    )


def _clean_up(answer: GroundedAnswer, registry: TurnRegistry) -> GroundedAnswer:
    answer = tidy_insufficient(answer)
    answer = fix_uuid_citations(answer)
    answer = reindex_citations(answer)
    answer = prune_unreferenced_citations(answer)
    return repair_excerpts(answer, registry)


def with_coverage(prompt: str, coverage: str) -> str:
    return f"Filings you have, by fiscal year:\n{coverage}\n\n{prompt}" if coverage else prompt


def previous_question(history: Sequence[UIMessage]) -> str | None:
    for message in reversed(history):
        if message.role == "user":
            return text_from_parts(message.parts).strip() or None
    return None


async def _yield_status_updates(
    status_queue: asyncio.Queue[tuple[str, str]],
    agent_task: asyncio.Task[GroundedAnswer],
) -> AsyncIterator[str]:
    while not agent_task.done():
        try:
            stage, message = await asyncio.wait_for(status_queue.get(), timeout=0.3)
        except TimeoutError:
            continue
        async for event in stream_status(stage, message):
            yield event

    while not status_queue.empty():
        stage, message = status_queue.get_nowait()
        async for event in stream_status(stage, message):
            yield event


async def run_turn(
    *,
    client: AsyncClient,
    thread_id: uuid.UUID,
    user: CurrentUser,
    user_message: UIMessage,
    thread_title: str,
    retriever: DocumentRetriever,
    history: Sequence[UIMessage] = (),
    coverage: str = "",
    document_ids: list[uuid.UUID] | None = None,
) -> AsyncIterator[str]:
    registry = TurnRegistry()
    loop = asyncio.get_running_loop()
    status_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

    def on_status(stage: str, message: str) -> None:
        loop.call_soon_threadsafe(status_queue.put_nowait, (stage, message))

    deps = DocumentAgentDeps(
        retriever=retriever,
        registry=registry,
        thread_id=thread_id,
        user_id=user.id,
        on_status=on_status,
        document_ids=document_ids,
    )
    query = text_from_parts(user_message.parts).strip()
    if not query:
        async for event in stream_error("User message is empty."):
            yield event
        return

    agent_task = asyncio.create_task(
        answer_question(
            with_coverage(query_with_history(query, history), coverage),
            deps,
            search_query=query,
            previous_question=previous_question(history),
        )
    )

    try:
        async for event in stream_status("analyzing", "Analyzing your question…"):
            yield event

        async for event in _yield_status_updates(status_queue, agent_task):
            yield event
    finally:
        # The visitor closed the page or pressed stop: do not keep using quota.
        if not agent_task.done():
            agent_task.cancel()

    try:
        grounded = await agent_task
    except Exception:
        log.error("Agent run failed: every model timed out or returned an error")
        async for event in stream_error(SERVICE_BUSY_MESSAGE):
            yield event
        return

    # Prune stale citations and kick off grounding validation concurrently
    # while we emit the "Verifying…" status — saves one serial API roundtrip.
    grounded = _clean_up(grounded, registry)
    validation_task = asyncio.create_task(
        GroundingValidator().validate(grounded, registry)
    )

    async for event in stream_status("verifying", "Verifying citations…"):
        yield event

    started = time.perf_counter()
    validation = await validation_task
    log.info("check done ok=%s in %.1fs", validation.ok, time.perf_counter() - started)
    if not validation.ok:
        log.warning("Validation failed: %s", validation.error)
        if validation.unsupported:
            confirmed = keep_confirmed_part(grounded, validation.unsupported)
            if confirmed is not None:
                log.info("kept the confirmed part of the answer")
                grounded, validation = confirmed, ValidationResult(ok=True)
            else:
                async for event in stream_status("verifying", "Correcting the answer…"):
                    yield event
                try:
                    second = await answer_question(
                        with_coverage(query_with_history(query, history), coverage),
                        deps,
                        search_query=query,
                        previous_question=previous_question(history),
                        feedback=validation.error,
                    )
                    second = _clean_up(second, registry)
                    checked = await GroundingValidator().validate(second, registry)
                    log.info("second attempt ok=%s", checked.ok)
                    if checked.ok:
                        grounded, validation = second, checked
                except Exception:
                    log.warning("Second attempt failed")

    async for event in stream_grounded_turn_and_persist(
        client=client,
        thread_id=thread_id,
        user_message=user_message,
        thread_title=thread_title,
        answer=grounded,
        registry=registry,
        validation=validation,
    ):
        yield event


async def run_definition(
    *,
    client: AsyncClient,
    thread_id: uuid.UUID,
    user_message: UIMessage,
    thread_title: str,
) -> AsyncIterator[str]:
    async for event in stream_status("analyzing", "Explaining the term…"):
        yield event
    try:
        text = await explain_term(text_from_parts(user_message.parts))
    except Exception:
        async for event in stream_error(SERVICE_BUSY_MESSAGE):
            yield event
        return
    async for event in stream_whole_message(
        client=client,
        thread_id=thread_id,
        user_message=user_message,
        thread_title=thread_title,
        message=plain_reply(text),
    ):
        yield event
