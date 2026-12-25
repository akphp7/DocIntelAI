import asyncio
import time

import pytest

from app.hedge import first_success


def _call(value, delay: float = 0.0, *, log: list | None = None, fail: bool = False):
    async def run():
        if log is not None:
            log.append(value)
        await asyncio.sleep(delay)
        if fail:
            raise RuntimeError(value)
        return value

    return run


async def test_fast_first_answer_never_uses_the_backup() -> None:
    log: list = []
    attempts = [("a", _call("a", log=log)), ("b", _call("b", log=log))]
    assert await first_success(attempts, start_next_after=0.2, timeout=1) == "a"
    assert log == ["a"]


async def test_slow_first_attempt_is_overtaken_by_the_backup() -> None:
    started = time.perf_counter()
    attempts = [("a", _call("a", 5)), ("b", _call("b", 0.05))]
    assert await first_success(attempts, start_next_after=0.1, timeout=9) == "b"
    assert time.perf_counter() - started < 1


async def test_failure_starts_the_backup_at_once() -> None:
    started = time.perf_counter()
    attempts = [("a", _call("a", fail=True)), ("b", _call("b"))]
    assert await first_success(attempts, start_next_after=5, timeout=9) == "b"
    assert time.perf_counter() - started < 1


async def test_slow_first_attempt_still_wins_if_the_backup_fails() -> None:
    attempts = [("a", _call("a", 0.3)), ("b", _call("b", fail=True))]
    assert await first_success(attempts, start_next_after=0.05, timeout=2) == "a"


async def test_error_when_everything_fails() -> None:
    attempts = [("a", _call("a", fail=True)), ("b", _call("b", 9))]
    with pytest.raises(RuntimeError, match="Every attempt failed"):
        await first_success(attempts, start_next_after=5, timeout=0.1)
