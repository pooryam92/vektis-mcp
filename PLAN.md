# Plan

## 1. Prep

- [x] Commit the current work on a branch
- [ ] Add ruff to the dev dependencies and config; run it once as a clean baseline
- [ ] Rename `tests/test_agb_tools.py` to `tests/test_server.py`
- [ ] Add a clock seam to the client so tests can freeze the fetch time
- [ ] Snapshot tool and resource schemas and responses on the current server, against the fixtures, as plain JSON
- [ ] Take the snapshots twice; require identical results
- [ ] Add a dev-only mock mode: run the server on stdio or HTTP through the real CLI, Vektis replaced by the fixtures, pacing off
- [ ] Mock mode fails on any request without a fixture; never falls back to live Vektis

## 2. Migrate

- [ ] Replace `mcp>=1.10,<2` with FastMCP 4; drop `uvicorn` as a direct dependency
- [ ] Regenerate `uv.lock`; `uv sync --locked` passes
- [ ] Remove the workarounds it makes unnecessary
- [ ] Keep the plain validation messages, as a middleware
- [ ] `show_banner=False`
- [ ] Port the tests to the FastMCP client; version test checks `serverInfo.version`
- [ ] Check: snapshots unchanged
- [ ] Check: two HTTP sessions with a nonzero interval share one evenly spaced request sequence, before removing the shared pacer
- [ ] Check: a unique fake argument never appears in stderr at INFO or DEBUG, and `httpx` stays quiet
- [ ] Check: HTTP works bound to `0.0.0.0`, and loopback still rejects foreign `Host` headers

## 3. Small additions

- [ ] `mask_error_details`, with input errors raised as `ToolError` / `ResourceError` so they still get through
- [ ] Test: bad AGB code, unknown kwalificatie and blocked page get through; an unexpected exception is hidden
- [ ] Tool titles
- [ ] Title and JSON MIME type on the codes resource
- [ ] Update the snapshots for these fields only

## 4. Docs

- [ ] Rewrite the README from scratch: standard layout and best practices, a clear high-level "How it works", compact
- [ ] Rename `docs/design.md` to `docs/architecture.md`
- [ ] Update `docs/tools.md` and `docs/architecture.md`
- [ ] Fix links to renamed docs

## 5. Cleanup

- [ ] Remove unnecessary code comments

## 6. Finish

- [ ] Full test suite
- [ ] Stdio and HTTP tests call every tool and read the codes resource against the mock
- [ ] A slow or failed startup fails the transport tests instead of skipping them
- [ ] Keep the unmocked stdio startup test
- [ ] One real client session (Inspector or Claude Code) in mock mode, over stdio and HTTP
- [ ] Delete this file

## Later

- Interactive views in the chat
- Prompts
- Release: CI, PyPI, MCP Registry, CHANGELOG

## Dropped

- Asking the user to pick between ambiguous records
- Background tasks
- Record resource
- Response caching, progress updates, cache hints, autocomplete, icons
- Separate overview, deployment guide, CONTRIBUTING, `docs/sources/`
- `py.typed`, type-checking config
- `fastmcp-slim`
