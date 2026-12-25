"""Gemini query embedding for live retrieval."""

from __future__ import annotations

from google import genai
from google.genai import types

from app.config import settings


_client_instance: genai.Client | None = None


def _client() -> genai.Client:
    global _client_instance
    if _client_instance is None:
        _client_instance = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=12_000),
        )
    return _client_instance


def embed_query(text: str) -> list[float]:
    response = _client().models.embed_content(
        model=settings.gemini_embedding_model,
        contents=text,
        config=types.EmbedContentConfig(
            output_dimensionality=settings.gemini_embedding_dimensions,
        ),
    )
    embedding = list(response.embeddings[0].values)
    expected_dims = settings.gemini_embedding_dimensions
    if len(embedding) != expected_dims:
        raise ValueError(
            f"Expected embedding dimension {expected_dims}, got {len(embedding)}"
        )
    return embedding
