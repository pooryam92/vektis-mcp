from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from vektis_mcp import server
from vektis_mcp.agb import shared_pacing
from vektis_mcp.agb.client import AgbClient
from vektis_mcp.agb.errors import SourceBlocked, SourceUnavailable
from vektis_mcp.agb.shared_pacing import (
    BLOCK_PAUSE_SECONDS,
    SharedPacer,
    default_state_path,
)
from vektis_mcp.settings import Settings

RECORD_URL = "https://www.vektis.nl/agb-register/zorgverlener-01999001"


class FakeTime:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


@pytest.fixture
def time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "pacing.json"


def pacer(path: Path, time: FakeTime, interval: float = 1.0) -> SharedPacer:
    return SharedPacer(interval, path, clock=time.clock, sleep=time.sleep, wall_clock=time.clock)


async def test_two_pacers_on_one_file_take_turns(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time), pacer(path, time)
    began = time.now

    await one.wait()
    await two.wait()
    await one.wait()

    assert time.now - began == pytest.approx(2.0)


async def test_many_requests_in_a_row_only_keep_the_interval(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time), pacer(path, time)
    began = time.now
    for turn in range(200):
        await (one, two)[turn % 2].wait(60)

    assert time.now - began == pytest.approx(199.0)


async def test_a_refused_request_claims_no_slot(path: Path, time: FakeTime) -> None:
    shared = pacer(path, time, 10)
    await shared.wait()
    claimed = path.read_text()
    with pytest.raises(SourceUnavailable, match="already waiting.*try again in 10 seconds"):
        await shared.wait(5)

    assert path.read_text() == claimed


async def test_a_block_silences_every_pacer_until_the_pause_ends(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time), pacer(path, time)
    await one.pause()

    with pytest.raises(SourceBlocked, match="another 30 minute"):
        await two.wait()

    time.now += BLOCK_PAUSE_SECONDS
    await two.wait()


async def test_a_request_already_waiting_is_stopped_by_a_block(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time), pacer(path, time)
    await one.wait()

    async def blocked_meanwhile(seconds: float) -> None:
        await one.pause()
        time.now += seconds

    two.sleep = blocked_meanwhile
    with pytest.raises(SourceBlocked):
        await two.wait()


async def test_a_block_page_stops_the_next_call_before_it_is_sent(path: Path, time: FakeTime) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, html="<h1>Er is een onverwachte fout opgetreden (foutcode 606)</h1>")

    for _ in range(2):
        client = AgbClient(Settings(), pacer(path, time), transport=httpx.MockTransport(handler))
        with pytest.raises(SourceBlocked):
            await client.fetch_record(RECORD_URL)

    assert len(sent) == 1


@pytest.mark.parametrize("content", ["", "{", "[]", '{"last_start": "x", "paused_until": null}'])
async def test_a_damaged_file_counts_as_no_history(path: Path, time: FakeTime, content: str) -> None:
    path.parent.mkdir()
    path.write_text(content)

    await pacer(path, time).wait()

    assert json.loads(path.read_text()) == {"last_start": time.now, "paused_until": 0.0}


async def test_a_clock_set_back_does_not_lock_the_server_out(path: Path, time: FakeTime) -> None:
    shared = pacer(path, time)
    await shared.wait()
    await shared.pause()
    time.now -= 86_400

    await shared.wait(5)


async def test_without_a_usable_file_the_limits_still_hold_in_the_process(tmp_path: Path, time: FakeTime) -> None:
    (tmp_path / "file").write_text("")
    shared = pacer(tmp_path / "file" / "pacing.json", time)
    began = time.now

    await shared.wait()
    await shared.wait()
    assert time.now - began == pytest.approx(1.0)

    await shared.pause()
    with pytest.raises(SourceBlocked):
        await shared.wait()


async def test_a_small_clock_step_back_keeps_the_pause_and_does_not_lock_the_server_out(
    path: Path, time: FakeTime
) -> None:
    shared = pacer(path, time)
    await shared.pause()
    time.now -= 30
    with pytest.raises(SourceBlocked):
        await shared.wait()

    time.now += BLOCK_PAUSE_SECONDS + 30
    await shared.wait()
    time.now -= 300
    await shared.wait(5)


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs a device that refuses writes")
async def test_a_failed_write_keeps_pace_and_pause_in_the_process(
    path: Path, time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk: the file reads, but nothing can be saved."""
    real_open = shared_pacing._open
    monkeypatch.setattr(shared_pacing, "_open", lambda _: real_open(Path("/dev/full")))
    monkeypatch.setattr(shared_pacing, "_read", lambda _: shared_pacing._State())
    shared = pacer(path, time)
    began = time.now

    await shared.wait()
    await shared.wait()
    assert time.now - began == pytest.approx(1.0)

    await shared.pause()
    with pytest.raises(SourceBlocked):
        await shared.wait()


async def test_a_pause_that_could_not_be_saved_survives_the_next_read(
    path: Path, time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_pacing, "LOCK_TIMEOUT_SECONDS", 0.05)
    shared = pacer(path, time)
    async with pacer(path, time)._locked_state():
        await shared.pause()

    with pytest.raises(SourceBlocked):
        await shared.wait()
    # That refused call also saved the pause for the other processes.
    with pytest.raises(SourceBlocked):
        await pacer(path, time).wait()


async def test_a_pause_from_before_a_clock_step_does_not_erase_a_newer_one(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time), pacer(path, time)
    await one.pause()
    time.now -= 3600
    await two.pause()

    with pytest.raises(SourceBlocked):
        await one.wait()


async def test_a_longer_old_file_leaves_no_bytes_behind(path: Path, time: FakeTime) -> None:
    path.parent.mkdir()
    path.write_text(json.dumps({"last_start": 0.0, "paused_until": 0.0, "old": "x" * 200}))

    await pacer(path, time).wait()

    assert json.loads(path.read_text()) == {"last_start": time.now, "paused_until": 0.0}


async def test_a_file_that_stays_locked_does_not_hang_the_server(
    path: Path, time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_pacing, "LOCK_TIMEOUT_SECONDS", 0.05)
    async with pacer(path, time)._locked_state():
        await asyncio.wait_for(pacer(path, time).wait(), 2)


def test_the_default_file_is_in_the_user_cache_folder() -> None:
    assert default_state_path().parts[-2:] == ("vektis-mcp", "pacing.json")


def test_the_server_allows_slots_as_far_ahead_as_its_deadline(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_pacing_file_override", path)

    built = server._build_pacer(Settings(tool_deadline_seconds=120))

    assert isinstance(built, SharedPacer)
    assert built._max_wait == 120
