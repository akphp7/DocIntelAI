"""PydanticAI document agent: search first, then one grounded answer."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from pydantic_ai import Agent, UsageLimits
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.settings import ModelSettings

from app.assistant.deps import DocumentAgentDeps
from app.assistant.outputs import GroundedAnswer
from app.assistant.query_plan import plan_searches
from app.assistant.status import emit_agent_done, emit_agent_start
from app.assistant.tools import search_filings
from app.config import settings
from app.retrieval.types import RetrievedPassage, format_passages_for_agent

log = logging.getLogger(__name__)

_INSTRUCTIONS_PATH = Path(__file__).with_name("instructions.md")
INSTRUCTIONS = _INSTRUCTIONS_PATH.read_text(encoding="utf-8")

_document_agent: Agent[DocumentAgentDeps, GroundedAnswer] | None = None
_models: list[Model] | None = None


def get_document_agent() -> Agent[DocumentAgentDeps, GroundedAnswer]:
    global _document_agent
    if _document_agent is None:
        _document_agent = Agent(
            deps_type=DocumentAgentDeps,
            output_type=GroundedAnswer,
            instructions=INSTRUCTIONS,
            tools=[search_filings],
        )
    return _document_agent


def get_models() -> list[Model]:
    """Main model first, then the fallback."""
    global _models
    if _models is None:
        provider = GoogleProvider(api_key=settings.gemini_api_key)
        names = dict.fromkeys([settings.gemini_model, settings.gemini_fallback_model])
        _models = [GoogleModel(name, provider=provider) for name in names]
    return _models


def _prefetch(query: str, previous: str | None, deps: DocumentAgentDeps) -> list[RetrievedPassage]:
    passages: dict = {}
    for search in plan_searches(query, previous, deps.document_ids):
        hits = deps.retriever.search(search.text, filters=search.filters, top_k=search.top_k)
        if not hits and search.filters and search.filters.fiscal_years:
            wider = search.filters.model_copy(update={"fiscal_years": None})
            hits = deps.retriever.search(search.text, filters=wider, top_k=search.top_k)
        for hit in hits:
            passages.setdefault(hit.chunk_id, hit)
    return list(passages.values())


async def answer_question(
    query: str,
    deps: DocumentAgentDeps,
    *,
    search_query: str | None = None,
    previous_question: str | None = None,
) -> GroundedAnswer:
    """Search, then ask the model. Every step has a time limit, so this cannot hang."""
    started = time.perf_counter()
    deps.emit_status("searching", "Searching SEC filings…")
    passages: list[RetrievedPassage] = []
    try:
        passages = await asyncio.wait_for(
            asyncio.to_thread(_prefetch, search_query or query, previous_question, deps),
            settings.prefetch_timeout_seconds,
        )
    except Exception:
        log.exception("First search failed; the agent can still search by itself")
    log.info("search done passages=%d in %.1fs", len(passages), time.perf_counter() - started)

    prompt = query
    if passages:
        prompt = f"Retrieved passages:\n{format_passages_for_agent(passages)}\n\n{query}"

    error: BaseException | None = None
    for model in get_models():
        # Each attempt may cite only what that attempt was shown.
        deps.registry.passages_by_chunk_id.clear()
        deps.registry.register_many(passages)
        deps.search_count = 0
        attempt = time.perf_counter()
        emit_agent_start(
            deps,
            model=model.model_name,
            request_limit=settings.gemini_agent_request_limit,
        )
        try:
            result = await asyncio.wait_for(
                get_document_agent().run(
                    prompt,
                    model=model,
                    deps=deps,
                    model_settings=ModelSettings(
                        temperature=settings.gemini_agent_temperature,
                        timeout=settings.agent_timeout_seconds,
                    ),
                    usage_limits=UsageLimits(
                        request_limit=settings.gemini_agent_request_limit
                    ),
                ),
                settings.agent_timeout_seconds,
            )
        except Exception as exc:
            error = exc
            log.warning(
                "Model %s failed after %.1fs: %s: %s",
                model.model_name,
                time.perf_counter() - attempt,
                type(exc).__name__,
                exc,
            )
            continue
        usage = result.usage
        log.info(
            "answer done model=%s requests=%s extra_searches=%s in %.1fs",
            model.model_name,
            usage.requests,
            usage.tool_calls,
            time.perf_counter() - attempt,
        )
        emit_agent_done(
            deps,
            requests=usage.requests or 0,
            tool_calls=usage.tool_calls or 0,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )
        return result.output
    raise RuntimeError("All models failed") from error


def run_document_agent(query: str, deps: DocumentAgentDeps) -> GroundedAnswer:
    """Synchronous wrapper for scripts and integration tests."""
    global _models
    _models = None  # clients belong to one event loop
    return asyncio.run(answer_question(query, deps))
