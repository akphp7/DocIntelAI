"""Coordinates one chat turn: agent → validate → stream → persist."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence

from supabase import AsyncClient

from app.assistant.agent import answer_question
from app.assistant.deps import DocumentAgentDeps, TurnRegistry
from app.assistant.outputs import GroundedAnswer
from app.auth.dependencies import CurrentUser
from app.chat.messages import text_from_parts
from app.chat.streaming import (
    SERVICE_BUSY_MESSAGE,
    stream_grounded_turn_and_persist,
    stream_error,
    stream_status,
)
from app.grounding.validator import (
    GroundingValidator,
    fix_uuid_citations,
    prune_unreferenced_citations,
    reindex_citations,
    repair_excerpts,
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


def _previous_question(history: Sequence[UIMessage]) -> str | None:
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
    )
    query = text_from_parts(user_message.parts).strip()
    if not query:
        async for event in stream_error("User message is empty."):
            yield event
        return

    agent_task = asyncio.create_task(
        answer_question(
            query_with_history(query, history),
            deps,
            search_query=query,
            previous_question=_previous_question(history),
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
    grounded = fix_uuid_citations(grounded)
    grounded = reindex_citations(grounded)
    grounded = prune_unreferenced_citations(grounded)
    grounded = repair_excerpts(grounded, registry)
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
