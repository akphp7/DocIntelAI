"""Explain a general finance or accounting term. Never states facts about a company."""

from __future__ import annotations

import asyncio
import logging

from google import genai
from google.genai import types

from app.config import settings

log = logging.getLogger(__name__)

LABEL = "*General explanation, not taken from a filing.*"
_PROMPT = """\
Explain this finance, accounting or business term to a student in 2 to 4 short sentences.
Give the formula if there is one, with a made-up example using round numbers.
Do not mention any real company, and do not state any real figure or event.
If the message is not about finance, accounting or business, reply with exactly: OFF_TOPIC

Message: """
OFF_TOPIC_REPLY = (
    "That's outside what I can help with. I answer questions about company annual reports, "
    "and I can explain finance terms that appear in them."
)
_client: genai.Client | None = None


def _generate(query: str, model: str) -> str:
    global _client
    if _client is None:
        _client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=15_000),
        )
    response = _client.models.generate_content(
        model=model,
        contents=_PROMPT + query,
        config=types.GenerateContentConfig(temperature=0.2),
    )
    return (response.text or "").strip()


async def explain_term(query: str) -> str:
    for model in (settings.gemini_model, settings.gemini_fallback_model):
        try:
            text = await asyncio.to_thread(_generate, query, model)
        except Exception as exc:
            log.warning("Definition with %s failed: %s", model, exc)
            continue
        if text:
            return OFF_TOPIC_REPLY if "OFF_TOPIC" in text else f"{text}\n\n{LABEL}"
    raise RuntimeError("No model could answer")
