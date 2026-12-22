"""The pacing file shared by all server processes, on a fake clock."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from vektis_mcp.agb import shared_pacing
from vektis_mcp.agb.client import AgbClient
from vektis_mcp.agb.errors import SourceBlocked, SourceUnavailable
from vektis_mcp.agb.shared_pacing import (
    BLOCK_PAUSE_SECONDS,
    MAX_REQUESTS_PER_WINDOW,
    WINDOW_SECONDS,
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


async def test_the_request_cap_counts_every_pacer_and_clears_after_the_window(path: Path, time: FakeTime) -> None:
    one, two = pacer(path, time, 0), pacer(path, time, 0)
    for turn in range(MAX_REQUESTS_PER_WINDOW):
        await (one, two)[turn % 2].wait(60)

    with pytest.raises(SourceUnavailable, match="request limit.*try again in 600 seconds"):
        await one.wait(60)

    time.now += WINDOW_SECONDS
    await two.wait(60)


async def test_a_refused_request_claims_no_slot(path: Path, time: FakeTime) -> None:
    shared = pacer(path, time, 10)
    await shared.wait()
    with pytest.raises(SourceUnavailable):
        await shared.wait(5)

    assert len(json.loads(path.read_text())["starts"]) == 1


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


@pytest.mark.parametrize("content", ["", "{", "[]", '{"starts": "x", "paused_until": null}'])
async def test_a_damaged_file_counts_as_no_history(path: Path, time: FakeTime, content: str) -> None:
    path.parent.mkdir()
    path.write_text(content)

    await pacer(path, time).wait()

    assert json.loads(path.read_text()) == {"starts": [time.now], "paused_until": 0.0}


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


async def test_a_file_that_stays_locked_does_not_hang_the_server(
    path: Path, time: FakeTime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_pacing, "LOCK_TIMEOUT_SECONDS", 0.05)
    async with pacer(path, time)._locked_state():
        await asyncio.wait_for(pacer(path, time).wait(), 2)


def test_the_default_file_is_in_the_user_cache_folder() -> None:
    assert default_state_path().parts[-2:] == ("vektis-mcp", "pacing.json")
