from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable

from ..settings import Settings

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class Pacer:
    """Minimum interval between request starts in one process.

    The lock is never held across a transaction, so a slow response does not block others.
    """

    def __init__(
        self,
        interval_seconds: float,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if interval_seconds < 0:
            raise ValueError(f"interval_seconds must not be negative, got {interval_seconds}")
        self.interval_seconds = float(interval_seconds)
        self.clock = clock
        self.sleep = sleep
        self._lock = asyncio.Lock()
        self._last_start: float | None = None

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> Pacer:
        return cls(settings.request_interval_seconds, clock=clock, sleep=sleep)

    @property
    def locked(self) -> bool:
        return self._lock.locked()

    async def pause(self) -> None:
        """Only the shared pacer acts on this."""

    async def wait(self, budget: float = math.inf) -> None:
        """Wait for a slot. Only the shared pacer enforces `budget`, by refusing upfront."""
        async with self._lock:
            now = self.clock()
            last = self._last_start
            if last is not None:
                due = last + self.interval_seconds
                if due > now:
                    await self.sleep(due - now)
                    # Advance even if a fake clock does not move on sleep.
                    now = max(self.clock(), due)
            self._last_start = now
