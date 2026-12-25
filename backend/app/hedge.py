"""Ask a second model when the first is slow, and use whichever answers first."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence

log = logging.getLogger(__name__)


async def first_success[T](
    attempts: Sequence[tuple[str, Callable[[], Awaitable[T]]]],
    *,
    start_next_after: float,
    timeout: float,
) -> T:
    """Run the first attempt; add the next one if it fails or is still busy after a delay.

    Waiting for a full timeout before trying a backup makes one slow call very expensive.
    The backup only costs an extra request when the first is already unusually slow.
    """
    waiting = list(attempts)
    running: dict[asyncio.Task[T], tuple[str, float]] = {}
    last_error: BaseException | None = None

    def start_next() -> None:
        name, call = waiting.pop(0)
        task = asyncio.ensure_future(asyncio.wait_for(call(), timeout))
        running[task] = (name, time.perf_counter())

    start_next()
    try:
        while running:
            done, _ = await asyncio.wait(
                running,
                timeout=start_next_after if waiting else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                name, started = running.pop(task)
                seconds = time.perf_counter() - started
                error = task.exception()
                if error is None:
                    log.info("%s finished in %.1fs", name, seconds)
                    return task.result()
                last_error = error
                log.warning(
                    "%s failed after %.1fs: %s: %s",
                    name, seconds, type(error).__name__, str(error)[:200],
                )  # fmt: skip
            if waiting:
                start_next()
    finally:
        for task in running:
            task.cancel()
    raise RuntimeError("Every attempt failed") from last_error
