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
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("VEKTIS_UPDATE_SNAPSHOTS") == "1"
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

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        self._next_id = 0

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        while True:
            line = self._process.stdout.readline()  # type: ignore[union-attr]
            if not line:
                raise RuntimeError(f"server closed stdout while waiting for {method}")
            message = json.loads(line)  # anything on stdout that is not JSON-RPC fails here
            if message.get("id") == request_id:
                message.pop("jsonrpc")
                message.pop("id")
                return message

    def _send(self, message: dict[str, Any]) -> None:
        self._process.stdin.write(json.dumps(message) + "\n")  # type: ignore[union-attr]
        self._process.stdin.flush()  # type: ignore[union-attr]


def capture() -> dict[str, Any]:
    """Run one mock server and record every discovery list, tool call and resource read."""
    env = {**os.environ, "VEKTIS_MAX_RETRIES": "0", "VEKTIS_REQUEST_INTERVAL_SECONDS": "0"}
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.mock_vektis", "--log-level", "WARNING"],
        cwd=PROJECT_ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        session = RawSession(process)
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
        process.stdin.close()  # type: ignore[union-attr]
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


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
