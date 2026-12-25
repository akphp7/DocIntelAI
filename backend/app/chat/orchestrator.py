"""Coordinates one chat turn: agent → validate → stream → persist."""

from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
from collections.abc import AsyncIterator

from supabase import AsyncClient

from app.assistant.agent import run_document_agent
from app.assistant.deps import DocumentAgentDeps, TurnRegistry
from app.assistant.outputs import GroundedAnswer
from app.auth.dependencies import CurrentUser
from app.chat.messages import text_from_parts
from app.chat.streaming import (
    stream_grounded_turn_and_persist,
    stream_error,
    stream_status,
)
from app.grounding.validator import GroundingValidator, prune_unreferenced_citations, fix_uuid_citations, reindex_citations
from app.retrieval.retriever import DocumentRetriever
from app.schemas.chat import UIMessage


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
        asyncio.to_thread(run_document_agent, query, deps)
    )

    async for event in stream_status("analyzing", "Analyzing your question…"):
        yield event

    async for event in _yield_status_updates(status_queue, agent_task):
        yield event

    try:
        grounded = await agent_task
    except Exception as exc:
        traceback.print_exc()
        print(f"[AGENT FAILED] {exc}", flush=True)
        async for event in stream_error(f"Assistant run failed: {exc}"):
            yield event
        return

    # Prune stale citations and kick off grounding validation concurrently
    # while we emit the "Verifying…" status — saves one serial API roundtrip.
    grounded = fix_uuid_citations(grounded)
    grounded = reindex_citations(grounded)
    grounded = prune_unreferenced_citations(grounded)
    validation_task = asyncio.create_task(
        GroundingValidator().validate(grounded, registry)
    )

    async for event in stream_status("verifying", "Verifying citations…"):
        yield event

    validation = await validation_task
    if not validation.ok:
        print(f"[VALIDATION FAILED] {validation.error}", flush=True)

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
