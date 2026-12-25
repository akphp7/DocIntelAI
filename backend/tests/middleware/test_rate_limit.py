"""Unit tests for the sliding-window rate limiter.

These tests use asyncio and mock time.monotonic() to simulate rapid successive
requests without needing to sleep or make real LLM/network calls.
Run with:
    uv run pytest tests/middleware/test_rate_limit.py -v
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

# --------------------------------------------------------------------------- #
# Helpers                                                                       #
# --------------------------------------------------------------------------- #


def _fresh_module():
    """Re-import rate_limit with a clean module-level state for test isolation."""
    import app.middleware.rate_limit as mod
    # Reset internal state between tests
    mod._windows.clear()
    mod._locks.clear()
    return mod


# --------------------------------------------------------------------------- #
# Tests                                                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_first_five_requests_are_allowed():
    """Five requests within the window should all succeed."""
    mod = _fresh_module()
    # Simulate 5 requests at t=0
    with patch("app.middleware.rate_limit.time.monotonic", return_value=0.0):
        for _ in range(5):
            await mod.check_rate_limit("user-abc")  # should not raise


@pytest.mark.asyncio
async def test_sixth_request_raises_429():
    """The 6th request within the window must raise HTTP 429."""
    from fastapi import HTTPException

    mod = _fresh_module()
    with patch("app.middleware.rate_limit.time.monotonic", return_value=0.0):
        for _ in range(5):
            await mod.check_rate_limit("user-abc")
        with pytest.raises(HTTPException) as exc_info:
            await mod.check_rate_limit("user-abc")
    assert exc_info.value.status_code == 429
    assert "Retry-After" in exc_info.value.headers


@pytest.mark.asyncio
async def test_window_slides_and_allows_new_requests_after_expiry():
    """After WINDOW_SECONDS, the oldest timestamps expire and new requests succeed."""
    mod = _fresh_module()
    # Fill the window at t=0
    with patch("app.middleware.rate_limit.time.monotonic", return_value=0.0):
        for _ in range(5):
            await mod.check_rate_limit("user-xyz")

    # Advance time past the window — all 5 old timestamps should evict
    with patch(
        "app.middleware.rate_limit.time.monotonic",
        return_value=float(mod.WINDOW_SECONDS + 1),
    ):
        await mod.check_rate_limit("user-xyz")  # should succeed without raising


@pytest.mark.asyncio
async def test_different_users_have_independent_windows():
    """Rate limit state is isolated per user_id."""
    from fastapi import HTTPException

    mod = _fresh_module()
    with patch("app.middleware.rate_limit.time.monotonic", return_value=0.0):
        for _ in range(5):
            await mod.check_rate_limit("user-A")

        # user-A is now blocked
        with pytest.raises(HTTPException):
            await mod.check_rate_limit("user-A")

        # user-B is unaffected
        await mod.check_rate_limit("user-B")  # should not raise


@pytest.mark.asyncio
async def test_retry_after_header_is_correct():
    """Retry-After header value must reflect time until the oldest slot expires."""
    from fastapi import HTTPException

    mod = _fresh_module()
    # Fill at t=10
    with patch("app.middleware.rate_limit.time.monotonic", return_value=10.0):
        for _ in range(5):
            await mod.check_rate_limit("user-hdr")

    # Try again at t=20 — oldest slot was at t=10, so 60-10=50s remain
    with patch("app.middleware.rate_limit.time.monotonic", return_value=20.0):
        with pytest.raises(HTTPException) as exc_info:
            await mod.check_rate_limit("user-hdr")

    retry_after = int(exc_info.value.headers["Retry-After"])
    # Should be ~50 (60 - (20 - 10)) = 50, +1 for rounding
    assert 49 <= retry_after <= 51


def test_daily_limit_blocks_after_cap(monkeypatch) -> None:
    from fastapi import HTTPException

    mod = _fresh_module()
    mod._daily.clear()
    monkeypatch.setattr(mod.settings, "daily_question_limit", 2)
    mod.check_daily_limit()
    mod.check_daily_limit()
    with pytest.raises(HTTPException) as exc:
        mod.check_daily_limit()
    assert exc.value.status_code == 429
    mod._daily.clear()
