"""Pacing shared by every server process of one user.

Each stdio client starts its own server, which would multiply the request rate, so the
schedule lives in a locked file. It holds timestamps only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from .errors import SourceBlocked, SourceUnavailable
from .pacing import Clock, Pacer, Sleep

logger = logging.getLogger("vektis_mcp.agb.pacing")

BLOCK_PAUSE_SECONDS = 1800.0
#: The file is held for milliseconds; longer means something is wrong.
LOCK_TIMEOUT_SECONDS = 2.0
LOCK_POLL_SECONDS = 0.01
#: Slack for a system clock set back a little.
CLOCK_STEP_SECONDS = 600.0


def default_state_path() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "vektis-mcp" / "pacing.json"


@dataclass
class _State:
    """Wall-clock times, comparable between processes."""

    last_start: float = 0.0
    paused_until: float = 0.0


class SharedPacer(Pacer):
    """A `Pacer` with a shared schedule; without a usable file, limits hold per process."""

    def __init__(
        self,
        interval_seconds: float,
        path: Path,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        wall_clock: Clock = time.time,
        max_wait_seconds: float = 60.0,
    ) -> None:
        super().__init__(interval_seconds, clock=clock, sleep=sleep)
        self._path = path
        self._wall_clock = wall_clock
        #: No caller waits longer, so a slot further ahead means the clock was set back.
        self._max_wait = max_wait_seconds
        self._state = _State()
        self._warned = False

    async def wait(self, budget: float = math.inf) -> None:
        async with self._locked_state() as state:
            now = self._wall_clock()
            self._raise_if_paused(state, now)
            slot = max(now, state.last_start + self.interval_seconds)
            delay = slot - now
            if delay >= budget:
                raise SourceUnavailable(
                    f"too many requests to Vektis are already waiting on this machine "
                    f"(sent {self.interval_seconds:g}s apart); try again in {math.ceil(delay)} seconds"
                )
            state.last_start = slot
        if delay > 0:
            await self.sleep(delay)
            # Another request may have been blocked while this one waited.
            async with self._locked_state() as state:
                self._raise_if_paused(state, self._wall_clock())

    async def pause(self) -> None:
        async with self._locked_state() as state:
            state.paused_until = self._wall_clock() + BLOCK_PAUSE_SECONDS
        logger.warning("event=paused seconds=%.0f", BLOCK_PAUSE_SECONDS)

    @staticmethod
    def _raise_if_paused(state: _State, now: float) -> None:
        if state.paused_until > now:
            minutes = math.ceil((state.paused_until - now) / 60)
            raise SourceBlocked(
                "Vektis recently blocked a request from this machine, so nothing is sent "
                f"for another {minutes} minute(s). Do not retry before then."
            )

    @contextlib.asynccontextmanager
    async def _locked_state(self) -> AsyncIterator[_State]:
        """The state, saved afterwards even if the caller is refused."""
        try:
            handle = await self._open_locked()
        except OSError as exc:
            self._warn(exc)
            self._prune(self._state)
            yield self._state
            return
        with handle:  # closing releases the lock
            self._prune(self._state)
            try:
                stored = _read(handle)
            except OSError as exc:
                self._warn(exc)
            else:
                # Pruned apart, so a stale time cannot win. What was not saved earlier still counts.
                self._prune(stored)
                self._state.last_start = max(self._state.last_start, stored.last_start)
                self._state.paused_until = max(self._state.paused_until, stored.paused_until)
            try:
                yield self._state
            finally:
                try:
                    _write(handle, self._state)
                except OSError as exc:
                    self._warn(exc)

    async def _open_locked(self) -> IO[bytes]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle = _open(self._path)
        try:
            give_up = time.monotonic() + LOCK_TIMEOUT_SECONDS
            while not _try_lock(handle):
                if time.monotonic() >= give_up:
                    raise TimeoutError("the pacing file stayed locked")
                await asyncio.sleep(LOCK_POLL_SECONDS)
        except BaseException:
            handle.close()
            raise
        return handle

    def _prune(self, state: _State) -> None:
        """Drop an expired pause, and times too far ahead (clock set back)."""
        now = self._wall_clock()
        if state.last_start > now + self._max_wait:
            state.last_start = 0.0
        if not now < state.paused_until <= now + BLOCK_PAUSE_SECONDS + CLOCK_STEP_SECONDS:
            state.paused_until = 0.0
        state.paused_until = min(state.paused_until, now + BLOCK_PAUSE_SECONDS)

    def _warn(self, exc: OSError) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("event=pacing_not_shared reason=%s", type(exc).__name__)


if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: IO[bytes]) -> bool:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            return False
        return True
else:
    import fcntl

    def _try_lock(handle: IO[bytes]) -> bool:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def _open(path: Path) -> IO[bytes]:
    """Create without truncating.

    Unbuffered, so a failed write raises at the write, not again on close.
    """
    return open(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "r+b", buffering=0)


def _read(handle: IO[bytes]) -> _State:
    """An empty or damaged file counts as no history."""
    handle.seek(0)
    try:
        raw = json.loads(handle.read())
        state = _State(float(raw["last_start"]), float(raw["paused_until"]))
    except (ValueError, KeyError, TypeError):
        return _State()
    return state


def _write(handle: IO[bytes], state: _State) -> None:
    handle.seek(0)
    handle.write(json.dumps({"last_start": state.last_start, "paused_until": state.paused_until}).encode())
    handle.truncate()
    handle.flush()
