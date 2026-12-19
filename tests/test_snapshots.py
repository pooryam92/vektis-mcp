"""Wire snapshots of the public MCP surface, taken through the mock server.

The server runs as `python -m tests.mock_vektis` over stdio and is driven with
raw JSON-RPC lines, so no MCP client library shapes what is recorded. Each
snapshot holds the parsed JSON results: nulls, omitted keys and list order all
show up in a diff.

Regenerate after an intended change with:

    VEKTIS_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_snapshots.py
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("VEKTIS_UPDATE_SNAPSHOTS") == "1"
#: Wait per JSON-RPC reply, so a stalled server fails the run instead of hanging it.
TIMEOUT_SECONDS = 60

#: Every tool call recorded, by snapshot key.
CALLS: dict[str, tuple[str, dict[str, Any]]] = {
    "search_zorgverleners": ("agb_search_zorgverleners", {"query": "01999"}),
    "search_zorgverleners_with_ended": (
        "agb_search_zorgverleners",
        {"query": "Testpersoon", "include_ended": True, "limit": 3},
    ),
    "search_organisaties": ("agb_search_organisaties", {"plaats": " Teststad ", "postcode": "1234 ab"}),
    "search_organisaties_with_ended": (
        "agb_search_organisaties",
        {"query": "Voorbeeld", "zorgsoort": "01", "kwalificaties": ["0100"], "include_ended": True},
    ),
    "record_zorgverlener": ("agb_get_record", {"agbcode": "01999001", "record_type": "zorgverlener"}),
    "record_zorgverlener_all_sections": (
        "agb_get_record",
        {
            "agbcode": "01999001",
            "record_type": "zorgverlener",
            "sections": ["basisregistratie", "contact", "kwalificaties", "erkenningen", "relaties"],
        },
    ),
    "record_zorgverlener_ended": ("agb_get_record", {"agbcode": "01999009", "sections": ["relaties"]}),
    "record_onderneming_all_sections": (
        "agb_get_record",
        {
            "agbcode": "01999100",
            "record_type": "onderneming",
            "sections": ["basisregistratie", "contact", "kwalificaties", "erkenningen", "relaties"],
        },
    ),
    "record_vestiging": (
        "agb_get_record",
        {"agbcode": "71999001", "record_type": "vestiging", "sections": ["contact", "relaties"]},
    ),
    "record_identity_only": ("agb_get_record", {"agbcode": "01999001", "record_type": "zorgverlener", "sections": []}),
    "record_ambiguous": ("agb_get_record", {"agbcode": "01999001"}),
    "record_not_found": ("agb_get_record", {"agbcode": "01999999"}),
    "lookup_zorgsoorten": ("agb_lookup_codes", {"entity_kind": "zorgverlener"}),
    "lookup_kwalificaties": ("agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "01"}),
    "lookup_query": ("agb_lookup_codes", {"entity_kind": "organisatie", "query": "huisarts"}),
    "lookup_no_match": ("agb_lookup_codes", {"entity_kind": "organisatie", "query": "zzzz"}),
    "error_bad_agbcode": ("agb_get_record", {"agbcode": "1000451"}),
    "error_bad_postcode": ("agb_search_organisaties", {"postcode": "94"}),
    "error_bad_kvknummer": ("agb_search_organisaties", {"kvknummer": "KvK123"}),
    "error_bad_zorgsoort_pattern": ("agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "1"}),
    "error_blank_query": ("agb_search_zorgverleners", {"query": " "}),
    "error_limit_zero": ("agb_search_zorgverleners", {"query": "01999", "limit": 0}),
    "error_no_criterion": ("agb_search_organisaties", {}),
    "error_unknown_kwalificatie": ("agb_search_zorgverleners", {"query": "01999", "kwalificaties": ["9999"]}),
    "error_unknown_zorgsoort": ("agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "99"}),
    "error_source_blocked": ("agb_get_record", {"agbcode": "01999606", "record_type": "zorgverlener"}),
    "error_source_unavailable": ("agb_get_record", {"agbcode": "01999503", "record_type": "zorgverlener"}),
    "error_parse": ("agb_get_record", {"agbcode": "01999200", "record_type": "zorgverlener"}),
}

RESOURCES = {
    "codes_zorgverlener": "vektis://codes/zorgverlener",
    "codes_organisatie": "vektis://codes/organisatie",
    "codes_unknown_side": "vektis://codes/ziekenhuis",
}


class RawSession:
    """Line-delimited JSON-RPC over a subprocess's stdin and stdout."""

    def __init__(self, process: subprocess.Popen[str], timeout: float = TIMEOUT_SECONDS) -> None:
        self._process = process
        self._timeout = timeout
        self._next_id = 0
        # readline() cannot time out, so a thread feeds a queue.
        self._lines: queue.Queue[str] = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        for line in self._process.stdout:  # type: ignore[union-attr]
            self._lines.put(line)
        self._lines.put("")  # EOF

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + self._timeout
        while True:
            # Checked per line: get() keeps returning queued lines past the deadline.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._timed_out(method, request_id)
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise self._timed_out(method, request_id) from None
            if not line:
                raise RuntimeError(f"server closed stdout while waiting for {method}")
            message = json.loads(line)  # anything on stdout that is not JSON-RPC fails here
            if message.get("id") == request_id:
                message.pop("jsonrpc")
                message.pop("id")
                return message

    def _timed_out(self, method: str, request_id: int) -> TimeoutError:
        self._process.kill()
        return TimeoutError(f"no reply to {method} (id {request_id}) within {self._timeout:g}s; server killed")

    def _send(self, message: dict[str, Any]) -> None:
        self._process.stdin.write(json.dumps(message) + "\n")  # type: ignore[union-attr]
        self._process.stdin.flush()  # type: ignore[union-attr]


def capture() -> dict[str, Any]:
    """Run one mock server and record every discovery list, tool call and resource read."""
    # A developer's VEKTIS_* or FASTMCP_* settings must not change the snapshots.
    env = {key: value for key, value in os.environ.items() if not key.startswith(("VEKTIS_", "FASTMCP_"))}
    env.update(VEKTIS_MAX_RETRIES="0", VEKTIS_REQUEST_INTERVAL_SECONDS="0")
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.mock_vektis", "--log-level", "WARNING"],
        cwd=PROJECT_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    session = RawSession(process)
    try:
        init = session.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "snapshot", "version": "0"},
            },
        )
        session.notify("notifications/initialized")
        result = init["result"]
        snapshot: dict[str, Any] = {
            "server": {"name": result["serverInfo"]["name"], "instructions": result.get("instructions")},
            "tools": session.request("tools/list"),
            "resource_templates": session.request("resources/templates/list"),
            "resources": session.request("resources/list"),
        }
        for key, (tool, arguments) in CALLS.items():
            snapshot[f"call/{key}"] = _parse_text_json(
                session.request("tools/call", {"name": tool, "arguments": arguments})
            )
        for key, uri in RESOURCES.items():
            snapshot[f"read/{key}"] = session.request("resources/read", {"uri": uri})
        return snapshot
    finally:
        try:
            process.stdin.close()  # type: ignore[union-attr]
        except BrokenPipeError:  # the server is already gone
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        session.reader.join(timeout=5)
        process.stdout.close()  # type: ignore[union-attr]


def test_a_silent_server_times_out_instead_of_hanging() -> None:
    """A child that never answers is killed at the deadline."""
    with subprocess.Popen(
        [sys.executable, "-c", "import sys, time; sys.stdin.readline(); time.sleep(60)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        session = RawSession(process, timeout=0.2)
        try:
            with pytest.raises(TimeoutError, match=r"no reply to tools/list \(id 1\) within 0\.2s"):
                session.request("tools/list")
            assert process.wait(timeout=5) != 0
        finally:
            process.kill()
            session.reader.join(timeout=5)


FLOOD = """
import sys
sys.stdin.readline()
lines = '{"jsonrpc": "2.0", "method": "notifications/message"}\\n' * 100
while True:
    sys.stdout.write(lines)
    sys.stdout.flush()
"""


def test_a_flood_of_notifications_still_times_out() -> None:
    """Notifications without a reply do not extend the deadline."""
    with subprocess.Popen(
        [sys.executable, "-c", FLOOD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        # Kills the flood if the deadline is ignored, so a regression fails, not hangs.
        watchdog = threading.Timer(5, process.kill)
        watchdog.start()
        session = RawSession(process, timeout=0.2)
        try:
            started = time.monotonic()
            with pytest.raises(TimeoutError, match=r"no reply to tools/list \(id 1\) within 0\.2s"):
                session.request("tools/list")
            assert time.monotonic() - started < 2
        finally:
            watchdog.cancel()
            process.kill()
            session.reader.join(timeout=5)


def _parse_text_json(response: dict[str, Any]) -> dict[str, Any]:
    """Replace JSON text content with its parsed value, so formatting is not compared but data is."""
    for block in response.get("result", {}).get("content", []):
        if block.get("type") != "text":
            continue
        try:
            parsed = json.loads(block["text"])
        except json.JSONDecodeError:
            continue
        del block["text"]
        block["text_json"] = parsed
    return response


def _path(key: str) -> Path:
    return SNAPSHOTS / (key.replace("/", "__") + ".json")


@pytest.fixture(scope="module")
def snapshot() -> dict[str, Any]:
    first = capture()
    second = capture()
    assert first == second, "two captures of the same fixtures differ"
    if UPDATE:
        SNAPSHOTS.mkdir(exist_ok=True)
        for old in SNAPSHOTS.glob("*.json"):
            old.unlink()
        for key, value in first.items():
            _path(key).write_text(
                json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
            )
    return first


def test_snapshot_set_is_complete(snapshot: dict[str, Any]) -> None:
    assert sorted(p.name for p in SNAPSHOTS.glob("*.json")) == sorted(_path(key).name for key in snapshot)


@pytest.mark.parametrize(
    "key",
    ["server", "tools", "resource_templates", "resources"]
    + [f"call/{key}" for key in CALLS]
    + [f"read/{key}" for key in RESOURCES],
)
def test_matches_snapshot(snapshot: dict[str, Any], key: str) -> None:
    expected = json.loads(_path(key).read_text(encoding="utf-8"))
    assert snapshot[key] == expected
