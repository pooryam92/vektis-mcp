"""CLI argument parsing. The server itself is never started here."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator

import pytest

from vektis_mcp.cli import build_parser, main

#: The root logger and those `_quiet_third_party_logs` touches.
TOUCHED_LOGGERS = ("", "httpx", "httpcore", "fastmcp", "mcp")


@pytest.fixture
def isolated_logging() -> Iterator[None]:
    """Restore the loggers main() reconfigures."""
    saved = [
        (log, log.level, log.handlers[:], log.propagate)
        for log in (logging.getLogger(name) for name in TOUCHED_LOGGERS)
    ]
    yield
    for log, level, handlers, propagate in saved:
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate


def test_defaults() -> None:
    args = build_parser().parse_args([])

    assert args.transport == "stdio"
    assert args.host == "127.0.0.1"
    assert args.port == 8000
    assert args.log_level == "INFO"


def test_explicit_arguments() -> None:
    args = build_parser().parse_args(
        ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9001", "--log-level", "debug"]
    )

    assert args.transport == "streamable-http"
    assert args.host == "0.0.0.0"
    assert args.port == 9001
    assert args.log_level == "DEBUG"


def test_unknown_transport_is_rejected() -> None:
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(["--transport", "carrier-pigeon"])

    assert excinfo.value.code == 2


def test_help_exits_zero() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])

    assert excinfo.value.code == 0


def test_stdio_run_is_invoked_with_logging_on_stderr(monkeypatch: pytest.MonkeyPatch, isolated_logging: None) -> None:
    from vektis_mcp import server

    calls: list[str] = []
    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: calls.append(transport))

    assert main(["--log-level", "WARNING"]) == 0
    assert calls == ["stdio"]
    assert logging.getLogger().level == logging.WARNING
    assert all(getattr(h, "stream", sys.stderr) is sys.stderr for h in logging.getLogger().handlers)


def test_streamable_http_passes_bind_address_and_path(monkeypatch: pytest.MonkeyPatch, isolated_logging: None) -> None:
    from vektis_mcp import server

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: calls.append((transport, kwargs)))

    assert main(["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9001"]) == 0
    assert calls == [
        (
            "streamable-http",
            {
                "host": "0.0.0.0",
                "port": 9001,
                "path": "/mcp",
                "show_banner": False,
                "uvicorn_config": {"log_config": None, "log_level": "info"},
            },
        )
    ]


def test_fastmcp_logs_go_through_the_root_handler_and_never_below_info(
    monkeypatch: pytest.MonkeyPatch, isolated_logging: None
) -> None:
    """FastMCP and the MCP SDK log tool arguments at DEBUG."""
    from vektis_mcp import server

    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: None)

    assert main(["--log-level", "DEBUG"]) == 0

    for name in ("fastmcp", "mcp"):
        log = logging.getLogger(name)
        assert log.handlers == []
        assert log.propagate is True
        assert log.getEffectiveLevel() == logging.INFO


def test_httpx_request_lines_are_kept_out_of_info_logs(monkeypatch: pytest.MonkeyPatch, isolated_logging: None) -> None:
    """httpx logs full URLs (and so AGB-codes) at INFO; the CLI silences that."""
    from vektis_mcp import server

    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: None)

    assert main(["--log-level", "INFO"]) == 0

    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING


@pytest.mark.parametrize("transport", ["stdio", "streamable-http"])
def test_bad_settings_fail_before_any_transport_starts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_logging: None,
    transport: str,
) -> None:
    """One line on stderr and a non-zero exit, on both transports: the HTTP
    server must not come up and answer `initialize` with bad settings."""
    from vektis_mcp import server

    calls: list[str] = []
    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: calls.append(transport))
    monkeypatch.setenv("VEKTIS_MAX_RETRIES", "abc")

    assert main(["--transport", transport]) == 2

    assert calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "vektis-mcp: configuration error: VEKTIS_MAX_RETRIES must be an integer, got 'abc'\n"


def test_cross_field_settings_errors_are_reported_too(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], isolated_logging: None
) -> None:
    from vektis_mcp import server

    monkeypatch.setattr(server.mcp, "run", lambda transport, **kwargs: None)
    monkeypatch.setenv("VEKTIS_HTTP_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("VEKTIS_TOOL_DEADLINE_SECONDS", "10")

    assert main([]) == 2
    assert "VEKTIS_TOOL_DEADLINE_SECONDS (10.0) must be at least" in capsys.readouterr().err
