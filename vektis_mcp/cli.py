"""Command line entry point. Stdio by default; Streamable HTTP on request."""

from __future__ import annotations

import argparse
import logging
import sys

LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def build_parser() -> argparse.ArgumentParser:
    """Parser for the vektis-mcp console script."""
    parser = argparse.ArgumentParser(prog="vektis-mcp", description="MCP server for the public Vektis AGB-register.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="stdio for a client-launched subprocess (default), streamable-http to serve over HTTP.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address for streamable-http (default: %(default)s).")
    parser.add_argument("--port", type=int, default=8000, help="Port for streamable-http (default: %(default)s).")
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        type=str.upper,
        default="INFO",
        help="Log level; logs always go to stderr (default: %(default)s).",
    )
    return parser


#: Same status argparse uses for bad usage.
CONFIG_ERROR_EXIT = 2


def main(argv: list[str] | None = None) -> int:
    """Validate settings, configure stderr logging, then run the server.

    Settings are checked before either transport starts, so a bad ``VEKTIS_*``
    value is one line on stderr instead of a traceback or a server that fails
    every session.
    """
    args = build_parser().parse_args(argv)

    from .settings import Settings

    try:
        Settings.from_env()
    except ValueError as exc:
        print(f"vektis-mcp: configuration error: {exc}", file=sys.stderr)
        return CONFIG_ERROR_EXIT

    # stdout carries MCP protocol messages on stdio, so every log line goes to stderr.
    logging.basicConfig(
        level=args.log_level,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        force=True,
    )

    from . import server  # imported late so stdout stays clean and import errors surface here

    _quiet_third_party_logs()

    if args.transport == "stdio":
        server.mcp.run(transport="stdio", show_banner=False)
    else:
        server.mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            path="/mcp",
            show_banner=False,
            # No log_config: uvicorn's records go through the root handler on stderr.
            uvicorn_config={"log_config": None, "log_level": args.log_level.lower()},
        )
    return 0


def _quiet_third_party_logs() -> None:
    """Keep tool arguments and looked-up codes out of the logs, at every level.

    httpx logs each request URL at INFO, and FastMCP and the MCP SDK log tool
    arguments at DEBUG, so those stay at WARNING and INFO; the client logs its own
    redacted request lines. FastMCP also installs its own handler on import, which
    is removed so its records use the root handler on stderr.
    """
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in ("fastmcp", "mcp"):
        log = logging.getLogger(name)
        for handler in log.handlers[:]:
            log.removeHandler(handler)
        log.propagate = True
        log.setLevel(max(logging.getLogger().level, logging.INFO))
