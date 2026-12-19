# Plan

## 1. Prepare

- [x] Commit the current uncommitted work

## 2. Move to FastMCP 4

- [ ] Switch from the SDK's built-in FastMCP to standalone FastMCP 4
- [ ] Support the latest MCP protocol (2026-07-28)
- [ ] Remove the workarounds FastMCP 4 makes unnecessary
- [ ] Keep the public tool contract unchanged
- [ ] Port the tests

## 3. Use the newer features

- [ ] Cache hints
- [ ] Autocomplete for code resources
- [ ] Titles and icons
- [ ] Progress updates and client messages
- [ ] Response caching and error handling middleware

## 4. Extra MCP features

- [ ] Record resource (`vektis://agb/{record_type}/{agbcode}`)
- [ ] Two or three prompts (check a provider, find providers in an area, who works where)

## 5. Docs

- [ ] Rewrite the README to a standard layout
- [ ] Add a high-level overview
- [ ] Add a deployment guide
- [ ] Rename `docs/design.md` to `docs/architecture.md`
- [ ] Move source notes to `docs/sources/agb.md`, ready for more Vektis sources
- [ ] Update the tool reference
- [ ] Fix every link to renamed docs (README, ROADMAP, code comments, fixtures README)
- [ ] Add CONTRIBUTING and CHANGELOG

## 6. Project hygiene

- [ ] Rename `tests/test_agb_tools.py` to `tests/test_server.py`
- [ ] Add ruff and type-checking config to `pyproject.toml`
- [ ] Add a `py.typed` marker
- [x] Commit `.python-version`

## 7. Finish

- [ ] Run the full test suite and a real client session
- [ ] Delete this file

## Later

- Interactive views in the chat
- Release: CI, PyPI, MCP Registry

## Dropped

- Asking the user to pick between ambiguous records
- Background tasks
