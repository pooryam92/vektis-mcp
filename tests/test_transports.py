"""The real CLI over stdio and Streamable HTTP, as separate processes.

Most tests launch `python -m tests.mock_vektis`, which is the production CLI
with Vektis replaced by the fixtures, and talk to it with FastMCP's client. A
server that does not come up in time fails the test; nothing here skips.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from importlib.metadata import version
from itertools import pairwise
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STARTUP_SECONDS = 30
TOOLS = ["agb_search_zorgverleners", "agb_search_organisaties", "agb_get_record", "agb_lookup_codes"]
MOCK = [sys.executable, "-m", "tests.mock_vektis"]


def clean_env(**overrides: str) -> dict[str, str]:
    """The caller's environment without any VEKTIS_* or FASTMCP_* setting, plus `overrides`."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("VEKTIS_", "FASTMCP_"))}
    return {**env, **overrides}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextmanager
def http_server(tmp_path: Path, *, host: str = "127.0.0.1", **env: str) -> Iterator[str]:
    """Run the mock server over Streamable HTTP and yield its `/mcp` URL."""
    port = free_port()
    stderr = (tmp_path / f"http-{port}.log").open("w", encoding="utf-8")
    process = subprocess.Popen(
        [*MOCK, "--transport", "streamable-http", "--host", host, "--port", str(port), "--log-level", "WARNING"],
        cwd=PROJECT_ROOT,
        env=clean_env(**env),
        stdout=subprocess.DEVNULL,
        stderr=stderr,
    )
    try:
        deadline = time.monotonic() + STARTUP_SECONDS
        while True:
            if process.poll() is not None:
                pytest.fail(f"the HTTP server exited with {process.returncode}: {_read(stderr)}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    pytest.fail(f"the HTTP server did not come up within {STARTUP_SECONDS}s: {_read(stderr)}")
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        stderr.close()


def _read(stream) -> str:
    stream.flush()
    return Path(stream.name).read_text(encoding="utf-8")


@asynccontextmanager
async def stdio_client(tmp_path: Path, args: list[str], **env: str) -> AsyncIterator[tuple[Client, Path]]:
    """Launch `args` over stdio and yield an initialized client and its stderr log."""
    errlog = tmp_path / "stderr.log"
    transport = StdioTransport(
        command=args[0],
        args=args[1:],
        env=clean_env(**env),
        cwd=str(PROJECT_ROOT),
        keep_alive=False,
        log_file=errlog,
    )
    async with asyncio.timeout(STARTUP_SECONDS), Client(transport, init_timeout=STARTUP_SECONDS) as client:
        yield client, errlog


async def exercise_every_tool(client: Client) -> None:
    """Call every tool and read the codes resource; assert fixture-specific results."""
    assert [tool.name for tool in await client.list_tools()] == TOOLS

    people = await client.call_tool("agb_search_zorgverleners", {"query": "01999"})
    assert [row["agbcode"] for row in people.structured_content["results"]] == ["01999001", "01999002"]

    organisations = await client.call_tool("agb_search_organisaties", {"plaats": "Teststad"})
    assert [row["record_type"] for row in organisations.structured_content["results"]] == ["onderneming", "vestiging"]

    record = await client.call_tool("agb_get_record", {"agbcode": "01999001", "record_type": "zorgverlener"})
    assert record.structured_content["record"]["naam"] == "A. Testpersoon"
    assert record.structured_content["record"]["retrieved_at"] == "2026-12-19T12:00:00Z"

    codes = await client.call_tool("agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "01"})
    assert {row["code"] for row in codes.structured_content["results"]} == {"0101", "0102", "0103", "0110"}

    contents = await client.read_resource("vektis://codes/zorgverlener")
    assert '"Huisartsen"' in contents[0].text


async def test_stdio_mock_serves_every_tool_and_the_codes_resource(tmp_path: Path) -> None:
    async with stdio_client(tmp_path, MOCK) as (client, _):
        await exercise_every_tool(client)


async def test_http_mock_serves_every_tool_and_the_codes_resource(tmp_path: Path) -> None:
    with http_server(tmp_path) as url:
        async with Client(StreamableHttpTransport(url)) as client:
            assert client.server_info.version == version("vektis-mcp")
            await exercise_every_tool(client)


async def test_two_http_sessions_share_one_paced_request_sequence(tmp_path: Path) -> None:
    """Pacing is per server process, not per MCP session."""
    interval = 0.4
    request_log = tmp_path / "requests.log"
    calls_per_session = 3

    async def lookups(url: str) -> None:
        async with Client(StreamableHttpTransport(url)) as client:
            for _ in range(calls_per_session):
                await client.call_tool("agb_get_record", {"agbcode": "01999001", "record_type": "zorgverlener"})

    with http_server(
        tmp_path,
        VEKTIS_REQUEST_INTERVAL_SECONDS=str(interval),
        VEKTIS_MOCK_REQUEST_LOG=str(request_log),
    ) as url:
        await asyncio.gather(lookups(url), lookups(url))

    starts = sorted(float(line.split()[0]) for line in request_log.read_text(encoding="utf-8").splitlines())
    assert len(starts) == 2 * calls_per_session
    gaps = [later - earlier for earlier, later in pairwise(starts)]
    assert min(gaps) >= interval * 0.9, gaps


async def test_two_stdio_servers_share_pace_and_pause(tmp_path: Path) -> None:
    """Each stdio client starts its own process; together they act as one client."""
    interval = 0.4
    request_log = tmp_path / "requests.log"
    env = {
        "VEKTIS_REQUEST_INTERVAL_SECONDS": str(interval),
        "VEKTIS_MOCK_REQUEST_LOG": str(request_log),
        "VEKTIS_MOCK_PACING_FILE": str(tmp_path / "cache" / "pacing.json"),
    }
    record = {"agbcode": "01999001", "record_type": "zorgverlener"}

    async def lookups(client: Client) -> None:
        for _ in range(3):
            await client.call_tool("agb_get_record", record)

    def starts() -> list[float]:
        return sorted(float(line.split()[0]) for line in request_log.read_text(encoding="utf-8").splitlines())

    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    async with (
        stdio_client(tmp_path / "one", MOCK, **env) as (one, _),
        stdio_client(tmp_path / "two", MOCK, **env) as (two, _),
    ):
        await asyncio.gather(lookups(one), lookups(two))
        assert len(starts()) == 6
        gaps = [later - earlier for earlier, later in pairwise(starts())]
        assert min(gaps) >= interval * 0.9, gaps

        blocked = {"agbcode": "01999606", "record_type": "zorgverlener"}
        first = await one.call_tool("agb_get_record", blocked, raise_on_error=False)
        second = await two.call_tool("agb_get_record", record, raise_on_error=False)

    assert "foutcode 606" in first.content[0].text
    assert second.content[0].text.startswith("source_blocked: Vektis recently blocked")
    assert len(starts()) == 7, "the second server sent a request during the pause"


def _initialize(url: str, host_header: str, origin: str | None = None) -> httpx.Response:
    headers = {"host": host_header, "accept": "application/json, text/event-stream"}
    if origin is not None:
        headers["origin"] = origin
    return httpx.post(
        url,
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        },
        timeout=10,
    )


def test_http_bound_to_all_interfaces_accepts_other_host_headers(tmp_path: Path) -> None:
    with http_server(tmp_path, host="0.0.0.0") as url:
        response = _initialize(url, "vektis.example:8000")

    assert response.status_code == 200, response.text


def test_http_on_loopback_rejects_foreign_host_headers(tmp_path: Path) -> None:
    with http_server(tmp_path) as url:
        foreign = _initialize(url, "attacker.example")
        local = _initialize(url, url.split("/")[2])

    assert foreign.status_code == 421
    assert local.status_code == 200, local.text


def test_http_behind_a_proxy_accepts_its_configured_host_and_origin(tmp_path: Path) -> None:
    """The reverse-proxy settings from docs/architecture.md."""
    env = {
        "FASTMCP_HTTP_ALLOWED_HOSTS": '["mcp.example.com"]',
        "FASTMCP_HTTP_ALLOWED_ORIGINS": '["https://app.example.com"]',
    }
    with http_server(tmp_path, **env) as url:
        no_origin = _initialize(url, "mcp.example.com")
        allowed = _initialize(url, "mcp.example.com", origin="https://app.example.com")
        foreign = _initialize(url, "mcp.example.com", origin="https://attacker.example")

    assert no_origin.status_code == 200, no_origin.text
    assert allowed.status_code == 200, allowed.text
    assert foreign.status_code == 403


def test_http_on_loopback_rejects_foreign_origin_headers(tmp_path: Path) -> None:
    with http_server(tmp_path) as url:
        local_host = url.split("/")[2]
        foreign = _initialize(url, local_host, origin="https://attacker.example")
        local = _initialize(url, local_host, origin=f"http://{local_host}")

    assert foreign.status_code == 403
    assert local.status_code == 200, local.text


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
async def test_arguments_never_reach_the_logs(tmp_path: Path, level: str) -> None:
    """Looked-up codes and names stay out of stderr, and httpx logs no request lines."""
    name, code, bad_code, kwalificatie = "Zqxvbnmtestnaam", "01999876", "86420X", "9753"
    async with stdio_client(tmp_path, [*MOCK, "--log-level", level]) as (client, errlog):
        await client.call_tool("agb_search_zorgverleners", {"query": name})
        await client.call_tool("agb_get_record", {"agbcode": code})
        invalid = await client.call_tool("agb_get_record", {"agbcode": bad_code}, raise_on_error=False)
        unknown = await client.call_tool(
            "agb_search_zorgverleners", {"query": name, "kwalificaties": [kwalificatie]}, raise_on_error=False
        )

    assert invalid.is_error and unknown.is_error
    log = errlog.read_text(encoding="utf-8")
    assert "event=startup" in log
    for secret in (name, code, bad_code, kwalificatie):
        assert secret not in log, f"{secret} leaked into the {level} log"
    assert "HTTP Request:" not in log


async def test_unmocked_stdio_startup_speaks_only_mcp_on_stdout(tmp_path: Path) -> None:
    """The unmocked server starts on real defaults, does no network I/O at startup
    and logs to stderr; any stray stdout line would break the handshake."""
    args = [sys.executable, "-m", "vektis_mcp"]
    async with stdio_client(tmp_path, args) as (client, errlog):
        tools = await client.list_tools()
        info = client.server_info

    assert info.name == "vektis"
    assert info.version == version("vektis-mcp")
    assert [tool.name for tool in tools] == TOOLS
    assert "event=startup" in errlog.read_text(encoding="utf-8")
