"""Gemini embedding generation for document chunks."""

from __future__ import annotations

from google import genai
from google.genai import types

from app.config import settings

EMBED_BATCH_SIZE = 100


_client_instance: genai.Client | None = None


def _client() -> genai.Client:
    global _client_instance
    if _client_instance is None:
        _client_instance = genai.Client(api_key=settings.gemini_api_key)
    return _client_instance


def embed_texts(texts: list[str], *, batch_size: int = EMBED_BATCH_SIZE) -> list[list[float]]:
    if not texts:
        return []

    expected_dims = settings.gemini_embedding_dimensions
    vectors: list[list[float]] = []

    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        response = _client().models.embed_content(
            model=settings.gemini_embedding_model,
            contents=batch,
            config=types.EmbedContentConfig(
                output_dimensionality=expected_dims,
            ),
        )
        # Gemini SDK preserves input order — no index sorting needed.
        for item in response.embeddings:
            embedding = list(item.values)
            if len(embedding) != expected_dims:
                raise ValueError(
                    f"Expected embedding dimension {expected_dims}, got {len(embedding)}"
                )
            vectors.append(embedding)

    return vectors
