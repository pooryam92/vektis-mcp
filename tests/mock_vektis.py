"""Run the real CLI with Vektis replaced by the test fixtures. Checkout only.

    uv run python -m tests.mock_vektis                        # stdio
    uv run python -m tests.mock_vektis --transport streamable-http --port 8000

Every source request is answered from `tests/fixtures/agb/`; a request no
fixture covers fails loudly, and nothing ever reaches the live site. Pacing is
off unless VEKTIS_REQUEST_INTERVAL_SECONDS is set, and the fetch time is frozen
so responses are reproducible. Set VEKTIS_MOCK_REQUEST_LOG to a file path to
record the monotonic start time of every source request, and
VEKTIS_MOCK_PACING_FILE to share pacing between mock processes through that file.

Codes served:

* zorgverlener 01999001 (active), 01999009 (ended)
* onderneming 01999100, and 01999001 so that an untyped lookup of 01999001 is ambiguous
* vestiging 71999001
* zorgverlener 01999606 (blocked page), 01999503 (HTTP 503), 01999200 (unparseable page)
* any other record URL is the rendered 404, so the record is not found
* searches return the zorgverlener or organisatie results fixture for their side
"""

from __future__ import annotations

import logging
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from vektis_mcp import cli, server
from vektis_mcp.agb.constants import FORM_URL, RESULTS_URL
from vektis_mcp.agb.slugs import encode_vestiging_slug

FIXTURES = Path(__file__).parent / "fixtures" / "agb"
RECORD_BASE = "https://www.vektis.nl/agb-register/"
FROZEN_NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
REQUEST_LOG_VAR = "VEKTIS_MOCK_REQUEST_LOG"
PACING_FILE_VAR = "VEKTIS_MOCK_PACING_FILE"
SIDE_COOKIE = "mock_side"

logger = logging.getLogger("vektis_mcp.mock")


class UnmockedRequest(RuntimeError):
    """A source request that no fixture answers."""


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _records() -> dict[str, tuple[int, str]]:
    onderneming = _fixture("record_onderneming.html")
    return {
        f"{RECORD_BASE}zorgverlener-01999001": (200, _fixture("record_zorgverlener.html")),
        f"{RECORD_BASE}zorgverlener-01999009": (200, _fixture("record_zorgverlener_ended.html")),
        f"{RECORD_BASE}onderneming-01999100": (200, onderneming),
        f"{RECORD_BASE}onderneming-01999001": (200, onderneming.replace("01999100", "01999001")),
        f"{RECORD_BASE}vestiging-{encode_vestiging_slug('71999001')}": (200, _fixture("record_vestiging.html")),
        f"{RECORD_BASE}zorgverlener-01999606": (200, _fixture("blocked_606.html")),
        f"{RECORD_BASE}zorgverlener-01999503": (503, ""),
        f"{RECORD_BASE}zorgverlener-01999200": (200, "<html><body>Onderhoud</body></html>"),
    }


RECORD_PREFIXES = tuple(f"{RECORD_BASE}{kind}-" for kind in ("zorgverlener", "onderneming", "vestiging"))


class FixtureRouter:
    """An `httpx.MockTransport` handler that serves the fixtures."""

    def __init__(self, request_log: Path | None = None) -> None:
        self._form = _fixture("search_form.html")
        self._results = {
            "zorgverlener": _fixture("search_results_zorgverlener.html"),
            "onderneming,vestiging": _fixture("search_results_organisatie.html"),
        }
        self._records = _records()
        self._not_found = _fixture("record_not_found.html")
        self._request_log = request_log

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if self._request_log is not None:
            with self._request_log.open("a", encoding="utf-8") as log:
                log.write(f"{time.monotonic():.6f} {request.method} {url}\n")
        if request.method == "GET" and url == FORM_URL:
            return httpx.Response(200, html=self._form)
        if request.method == "POST" and url == RESULTS_URL:
            side = parse_qs(request.content.decode())["zorgpartijtype"][0]
            return httpx.Response(
                302,
                headers={"location": f"{RESULTS_URL}#resultaten", "set-cookie": f"{SIDE_COOKIE}={side}; Path=/"},
            )
        if request.method == "GET" and url == RESULTS_URL:
            side = request.headers.get("cookie", "").partition(f"{SIDE_COOKIE}=")[2].split(";")[0]
            if side in self._results:
                return httpx.Response(200, html=self._results[side])
        if request.method == "GET" and url in self._records:
            status, html = self._records[url]
            return httpx.Response(status, html=html)
        if request.method == "GET" and url.startswith(RECORD_PREFIXES):
            return httpx.Response(404, html=self._not_found)
        logger.error("event=mock_unmatched method=%s url=%s", request.method, url)
        raise UnmockedRequest(f"no fixture for {request.method} {url}")


def install() -> None:
    """Point the server at the fixtures with pacing off and the fetch time frozen."""
    os.environ.setdefault("VEKTIS_REQUEST_INTERVAL_SECONDS", "0")
    log_path = os.environ.get(REQUEST_LOG_VAR)
    router = FixtureRouter(Path(log_path) if log_path else None)
    pacing_file = os.environ.get(PACING_FILE_VAR)
    server.configure(
        httpx.MockTransport(router),
        now=lambda: FROZEN_NOW,
        pacing_file=Path(pacing_file) if pacing_file else None,
    )


def main(argv: list[str] | None = None) -> int:
    install()
    print("vektis-mcp: mock mode, serving test fixtures instead of Vektis", file=sys.stderr)
    return cli.main(argv)


if __name__ == "__main__":
    sys.exit(main())
