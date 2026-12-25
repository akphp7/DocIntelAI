"""A stuck or failing AI service must never leave a question hanging."""

import asyncio
import json
import time
import uuid
from datetime import date
from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.assistant import agent as agent_module
from app.assistant.deps import DocumentAgentDeps, TurnRegistry
from app.retrieval.types import RetrievedPassage

CHUNK_ID = uuid.uuid4()


def _passage() -> RetrievedPassage:
    return RetrievedPassage(
        chunk_id=CHUNK_ID, document_id=uuid.uuid4(), chunk_index=0,
        text="Azure revenue increased 29%.", page=None, section=None, fusion_score=0.1,
        ticker="MSFT", company_name=None, form="10-K", filing_date=date(2024, 7, 30),
        fiscal_year=2024, accession_number="x",
    )


def _deps() -> DocumentAgentDeps:
    retriever = MagicMock()
    retriever.search.return_value = [_passage()]
    return DocumentAgentDeps(
        retriever=retriever, registry=TurnRegistry(),
        thread_id=uuid.uuid4(), user_id=uuid.uuid4(),
    )


async def _stuck(messages, info):
    await asyncio.sleep(60)


async def _quota(messages, info):
    raise RuntimeError("429 RESOURCE_EXHAUSTED")


async def _answers(messages, info):
    # The passages must already be in the first prompt.
    assert "Azure revenue increased 29%." in str(messages[0])
    args = {
        "answer": "Azure grew 29% [1].",
        "citations": [
            {"citation_index": 1, "chunk_id": str(CHUNK_ID), "excerpt": "increased 29%"}
        ],
    }
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(args))])


@pytest.fixture(autouse=True)
def _short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_module.settings, "agent_timeout_seconds", 0.3)


@pytest.mark.parametrize("broken", [_stuck, _quota])
async def test_fallback_model_answers_when_main_model_fails(monkeypatch, broken) -> None:
    monkeypatch.setattr(
        agent_module, "get_models", lambda: [FunctionModel(broken), FunctionModel(_answers)]
    )
    deps = _deps()
    result = await agent_module.answer_question("How did Azure grow in 2024?", deps)
    assert result.citations[0].chunk_id == CHUNK_ID
    assert CHUNK_ID in deps.registry.passages_by_chunk_id


async def test_question_fails_quickly_when_every_model_is_stuck(monkeypatch) -> None:
    monkeypatch.setattr(
        agent_module, "get_models", lambda: [FunctionModel(_stuck), FunctionModel(_stuck)]
    )
    started = time.perf_counter()
    with pytest.raises(RuntimeError, match="Every attempt failed"):
        await agent_module.answer_question("How did Azure grow in 2024?", _deps())
    assert time.perf_counter() - started < 5
