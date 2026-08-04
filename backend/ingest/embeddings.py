"""Gemini embedding generation for document chunks."""

from __future__ import annotations

import time
import random

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.config import settings

# Batch size tuned for free tier (10 RPM) — 20 texts per call, 8s sleep = ~7.5 RPM.
# Increase to 50 and reduce sleep to 2.0 if you have a paid billing account.
EMBED_BATCH_SIZE = 20

# Seconds to sleep between batches.
_INTER_BATCH_SLEEP = 8.0

# Max retries on 429 / transient errors before giving up.
_MAX_RETRIES = 8


_client_instance: genai.Client | None = None


def _client() -> genai.Client:
    global _client_instance
    if _client_instance is None:
        _client_instance = genai.Client(api_key=settings.gemini_api_key)
    return _client_instance


def _embed_batch_with_retry(batch: list[str], expected_dims: int) -> list[list[float]]:
    """Embed a single batch with exponential backoff on rate-limit and count errors."""
    delay = 10.0  # initial backoff in seconds
    for attempt in range(_MAX_RETRIES):
        try:
            wrapped_contents = [
                types.Content(parts=[types.Part(text=t)]) for t in batch
            ]
            response = _client().models.embed_content(
                model=settings.gemini_embedding_model,
                contents=wrapped_contents,
                config=types.EmbedContentConfig(
                    output_dimensionality=expected_dims,
                ),
            )
            vectors: list[list[float]] = []
            for item in response.embeddings:
                embedding = list(item.values)
                if len(embedding) != expected_dims:
                    raise ValueError(
                        f"Expected embedding dimension {expected_dims}, "
                        f"got {len(embedding)}"
                    )
                vectors.append(embedding)

            # Validate that the API returned the correct number of embeddings.
            if len(vectors) != len(batch):
                raise _IncompleteResponseError(
                    f"API returned {len(vectors)} embeddings for a batch of {len(batch)}"
                )

            return vectors

        except Exception as exc:
            if attempt < _MAX_RETRIES - 1:
                jitter = random.uniform(0, delay * 0.2)
                wait = delay + jitter
                reason = "network/API error"
                if isinstance(exc, _IncompleteResponseError):
                    reason = "incomplete response"
                elif isinstance(exc, genai_errors.ClientError) and exc.code == 429:
                    reason = "429 rate limit"
                print(
                    f"  [{reason}: {exc}] retrying batch, waiting {wait:.1f}s "
                    f"(attempt {attempt + 1}/{_MAX_RETRIES})..."
                )
                time.sleep(wait)
                delay *= 2  # exponential backoff
            else:
                raise

    raise RuntimeError("Max retries exceeded on embedding batch")  # unreachable


class _IncompleteResponseError(Exception):
    """Raised when the API returns fewer embeddings than requested."""
    pass


def embed_texts(texts: list[str], *, batch_size: int = EMBED_BATCH_SIZE) -> list[list[float]]:
    if not texts:
        return []

    # Sanitize: Gemini API drops empty or whitespace-only inputs, which causes
    # a batch count mismatch. Replace empty strings with a non-empty placeholder.
    sanitized_texts = [t if t.strip() else "[blank]" for t in texts]

    expected_dims = settings.gemini_embedding_dimensions
    vectors: list[list[float]] = []
    num_batches = (len(sanitized_texts) + batch_size - 1) // batch_size

    for batch_num, start in enumerate(range(0, len(sanitized_texts), batch_size)):
        batch = sanitized_texts[start : start + batch_size]
        print(f"  Batch {batch_num + 1}/{num_batches} ({len(batch)} texts)...")
        batch_vectors = _embed_batch_with_retry(batch, expected_dims)
        vectors.extend(batch_vectors)

        # Pause between batches to avoid per-minute quota spikes.
        if batch_num < num_batches - 1:
            time.sleep(_INTER_BATCH_SLEEP)

    return vectors
