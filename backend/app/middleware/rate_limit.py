"""Sliding-window per-user rate limiter for the /chat/stream endpoint.

Design:
- Each authenticated user gets an isolated asyncio.Lock + deque of request timestamps.
- On every call to check_rate_limit(), timestamps older than WINDOW_SECONDS are
  evicted (O(1) amortised deque.popleft). If the remaining count >= MAX_REQUESTS
  we raise HTTP 429 with a Retry-After header.
- State is in-process: correct for a single Uvicorn worker. For multi-worker or
  multi-pod deployments the next step is a shared Redis counter — intentionally
  left as a stated future improvement.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import UTC, datetime

from fastapi import HTTPException, status

from app.config import settings

# --------------------------------------------------------------------------- #
# Configuration                                                                 #
# --------------------------------------------------------------------------- #

WINDOW_SECONDS: int = 60
"""Rolling window duration in seconds."""

MAX_REQUESTS: int = 5
"""Maximum requests allowed per user within WINDOW_SECONDS."""

# --------------------------------------------------------------------------- #
# Internal state (module-level singletons, one entry per user_id)              #
# --------------------------------------------------------------------------- #

_windows: dict[str, deque[float]] = {}
_locks: dict[str, asyncio.Lock] = {}


# --------------------------------------------------------------------------- #
# Public API                                                                    #
# --------------------------------------------------------------------------- #


async def check_rate_limit(user_id: str) -> None:
    """Raise HTTP 429 if the user has exceeded MAX_REQUESTS in WINDOW_SECONDS.

    Args:
        user_id: The authenticated user's unique identifier (Supabase UUID).

    Raises:
        HTTPException: 429 Too Many Requests if the rate limit is exceeded,
            with a ``Retry-After`` header indicating seconds until retry is safe.
    """
    if user_id not in _locks:
        _locks[user_id] = asyncio.Lock()
        _windows[user_id] = deque()

    async with _locks[user_id]:
        now = time.monotonic()
        window = _windows[user_id]

        # Evict timestamps that have fallen outside the sliding window.
        while window and now - window[0] > WINDOW_SECONDS:
            window.popleft()

        if len(window) >= MAX_REQUESTS:
            # Oldest timestamp still in window tells us how long until a slot opens.
            oldest = window[0]
            retry_after = int(WINDOW_SECONDS - (now - oldest)) + 1
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Rate limit exceeded: {MAX_REQUESTS} requests per "
                    f"{WINDOW_SECONDS}s. Retry after {retry_after}s."
                ),
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(MAX_REQUESTS),
                    "X-RateLimit-Window": str(WINDOW_SECONDS),
                },
            )

        # Record this request timestamp.
        window.append(now)


_daily: dict[str, int] = {}


def check_daily_limit() -> None:
    """Cap total questions per UTC day so a public link cannot drain the AI quota."""
    today = datetime.now(UTC).date().isoformat()
    used = _daily.get(today, 0)
    if used >= settings.daily_question_limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="The demo has reached its daily question limit. Please try again tomorrow.",
        )
    _daily.clear()
    _daily[today] = used + 1
