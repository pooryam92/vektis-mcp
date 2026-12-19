# Plan

## 1. Prep

- [x] Commit the current work on a branch
- [ ] Add ruff config to `pyproject.toml`
- [ ] Rename `tests/test_agb_tools.py` to `tests/test_server.py`
- [ ] Snapshot tool schemas and responses on the current server, against the fixtures
- [ ] Add a mock mode: run the server on stdio or HTTP with Vektis replaced by the fixtures

## 2. Migrate

- [ ] Move to standalone FastMCP 4
- [ ] Remove the workarounds it makes unnecessary
- [ ] Keep the public tool contract unchanged
- [ ] Port the tests
- [ ] Check: validation error wording
- [ ] Check: logs never contain tool arguments
- [ ] Check: HTTP still works when bound to `0.0.0.0`

## 3. Small additions

- [ ] Tool titles
- [ ] `mask_error_details`
- [ ] Title and JSON MIME type on the codes resource

## 4. Docs

- [ ] Compact README with a "How it works" section
- [ ] Rename `docs/design.md` to `docs/architecture.md`
- [ ] Update `docs/tools.md`
- [ ] Fix links to renamed docs

## 5. Cleanup

- [ ] Remove unnecessary code comments

## 6. Finish

- [ ] Full test suite, snapshots unchanged
- [ ] Stdio and HTTP tests call every tool against the mock, not just list them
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
