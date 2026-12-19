# Plan

## 1. Prep

- [x] Commit the current work on a branch
- [ ] Add ruff to the dev dependencies and config; run it once as a clean baseline
- [ ] Rename `tests/test_agb_tools.py` to `tests/test_server.py`
- [ ] Snapshot tool and resource schemas and responses on the current server, against the fixtures (freeze `retrieved_at`)
- [ ] Add a dev-only mock mode: run the server on stdio or HTTP with Vektis replaced by the fixtures, pacing off

## 2. Migrate

- [ ] Move to standalone FastMCP 4; drop `uvicorn` as a direct dependency
- [ ] Remove the workarounds it makes unnecessary
- [ ] Keep the plain validation messages, as a middleware
- [ ] `show_banner=False`
- [ ] Port the tests
- [ ] Check: snapshots unchanged
- [ ] Check: lifespan runs once per process over HTTP before removing the shared pacer
- [ ] Check: logs never contain tool arguments, and `httpx` stays quiet
- [ ] Check: HTTP works bound to `0.0.0.0`, and loopback still rejects foreign `Host` headers

## 3. Small additions

- [ ] `mask_error_details`, with input errors raised as `ToolError` / `ResourceError` so they still get through
- [ ] Test: expected errors get through, unexpected ones are hidden
- [ ] Tool titles
- [ ] Title and JSON MIME type on the codes resource
- [ ] Update the snapshots for these fields only

## 4. Docs

- [ ] Compact README with a "How it works" section
- [ ] Rename `docs/design.md` to `docs/architecture.md`
- [ ] Update `docs/tools.md` and `docs/architecture.md`
- [ ] Fix links to renamed docs

## 5. Cleanup

- [ ] Remove unnecessary code comments

## 6. Finish

- [ ] Full test suite
- [ ] Stdio and HTTP tests call every tool and read the codes resource against the mock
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
