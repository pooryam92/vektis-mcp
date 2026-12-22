"""Pacing shared by every server process of one user on one machine.

Each stdio client starts its own server, so a per-process pacer multiplies the
request rate by the number of clients. This pacer keeps its schedule in one
small locked file: recent request times and, after a block, the time until which
nobody sends anything. The file holds timestamps only, never what was looked up.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from .errors import SourceBlocked, SourceUnavailable
from .pacing import Clock, Pacer, Sleep

logger = logging.getLogger("vektis_mcp.agb.pacing")

#: At most this many requests in any window, over all processes together.
WINDOW_SECONDS = 600.0
MAX_REQUESTS_PER_WINDOW = 60
#: How long every process stays silent after Vektis blocked one of them.
BLOCK_PAUSE_SECONDS = 1800.0
#: The file is held for milliseconds; past this something is wrong with it.
LOCK_TIMEOUT_SECONDS = 2.0
LOCK_POLL_SECONDS = 0.01


def default_state_path() -> Path:
    """The pacing file in the user's cache folder."""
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

    starts: list[float] = field(default_factory=list)
    paused_until: float = 0.0


class SharedPacer(Pacer):
    """A `Pacer` whose schedule lives in a file all server processes use.

    A caller claims the next free slot under the file lock and then sleeps
    without it. When the file cannot be used, the same limits apply to this
    process alone.
    """

    def __init__(
        self,
        interval_seconds: float,
        path: Path,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        wall_clock: Clock = time.time,
    ) -> None:
        super().__init__(interval_seconds, clock=clock, sleep=sleep)
        self._path = path
        self._wall_clock = wall_clock
        self._state = _State()
        self._warned = False

    async def wait(self, budget: float = math.inf) -> None:
        """Claim the next slot and sleep until it, or raise when `budget` seconds is too short."""
        async with self._locked_state() as state:
            now = self._wall_clock()
            self._raise_if_paused(state, now)
            slot = now
            if state.starts:
                slot = max(slot, state.starts[-1] + self.interval_seconds)
            if len(state.starts) >= MAX_REQUESTS_PER_WINDOW:
                slot = max(slot, state.starts[-MAX_REQUESTS_PER_WINDOW] + WINDOW_SECONDS)
            delay = slot - now
            if delay >= budget:
                raise SourceUnavailable(
                    f"this machine has reached its own request limit for Vektis "
                    f"({MAX_REQUESTS_PER_WINDOW} requests per {WINDOW_SECONDS / 60:.0f} minutes, "
                    f"{self.interval_seconds:g}s apart); try again in {math.ceil(delay)} seconds"
                )
            state.starts.append(slot)
        if delay > 0:
            await self.sleep(delay)
            # Another request may have been blocked while this one waited.
            async with self._locked_state() as state:
                self._raise_if_paused(state, self._wall_clock())

    async def pause(self) -> None:
        """Stop all processes from sending requests for a while, after a block."""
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
        """The current state, saved again when the block ends without an error."""
        try:
            handle = await self._open_locked()
        except OSError as exc:
            self._warn(exc)
            _prune(self._state, self._wall_clock())
            yield self._state
            return
        with handle:  # closing the file releases the lock
            try:
                self._state = _read(handle)
            except OSError as exc:
                self._warn(exc)
            _prune(self._state, self._wall_clock())
            yield self._state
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
    """Open for reading and writing, creating the file but never truncating it."""
    return open(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "r+b")


def _read(handle: IO[bytes]) -> _State:
    """The stored state; an empty or damaged file counts as no history."""
    handle.seek(0)
    try:
        raw = json.loads(handle.read())
        state = _State(sorted(float(start) for start in raw["starts"]), float(raw["paused_until"]))
    except (ValueError, KeyError, TypeError):
        return _State()
    return state


def _write(handle: IO[bytes], state: _State) -> None:
    handle.seek(0)
    handle.write(json.dumps({"starts": state.starts, "paused_until": state.paused_until}).encode())
    handle.truncate()
    handle.flush()


def _prune(state: _State, now: float) -> None:
    """Drop old times, and times too far ahead to be real (the system clock was set back)."""
    state.starts = [start for start in state.starts if now - WINDOW_SECONDS < start < now + WINDOW_SECONDS]
    if not now < state.paused_until <= now + BLOCK_PAUSE_SECONDS:
        state.paused_until = 0.0
