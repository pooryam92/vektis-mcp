# Vektis MCP

<!-- mcp-name: io.github.pooryam92/vektis-mcp -->

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/protocol-MCP-black)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

MCP server for the public [AGB-register](https://www.vektis.nl/agb-register) of
Vektis: search Dutch healthcare providers, practices and locations and read their
registrations. No API key, no account.

> Unofficial. This project is not affiliated with or endorsed by Vektis. Every
> tool call reads the public register live; nothing is stored.

**Voor Nederlandse gebruikers:** zoek zorgverleners, ondernemingen en vestigingen
in het AGB-register vanuit Claude, Cursor of een andere MCP-client. Stel vragen
in het Nederlands; de veldnamen in de antwoorden zijn dezelfde als op vektis.nl.
De stappen voor Claude en Codex vind je in het Nederlands via
[de pagina van Vektis MCP op Qontex](https://qontex.nl/uitbreiding/vektis-mcp).

## What you get

| Tool or resource | What it does |
| --- | --- |
| `agb_search_zorgverleners` | Find individual care providers by AGB-code or name, filtered by zorgsoort and kwalificaties |
| `agb_search_organisaties` | Find ondernemingen and vestigingen by code, name, plaats, postcode, kvknummer, zorgsoort or kwalificaties |
| `agb_get_record` | Read one exact registration, with optional sections: basisregistratie, contact, kwalificaties, erkenningen, relaties |
| `agb_lookup_codes` | Look up zorgsoort and kwalificatie codes by code or label, offline |
| `vektis://codes/{side}` | The full code table for `zorgverlener` or `organisatie`, as JSON |

Parameters, response fields and error formats are in [docs/tools.md](docs/tools.md).

## How it works

```mermaid
flowchart LR
    Client[MCP client] -->|stdio or HTTP| Server[vektis-mcp]
    Server -->|paced HTTPS| Vektis[vektis.nl/agb-register]
    Vektis -->|public pages| Parsers[HTML parsers]
    Parsers -->|typed JSON results| Client
```

There is no official API, so the server reads the same public pages a browser
would. Each search or record probe opens a fresh, short-lived HTTP session
(form, CSRF token, search or detail page), then closes it. All servers you run on
one machine share a single pace, one request per second by default,
and transient failures are retried with backoff within a fixed deadline per
search or probe. Parsers turn the HTML into typed results and fail loudly on
pages they do not recognize. When Vektis blocks an IP (its "foutcode 606" page),
the server reports `source_blocked` and pauses for 30 minutes. Details are in
[docs/architecture.md](docs/architecture.md).

## Quick start

You need [uv](https://docs.astral.sh/uv/), [git](https://git-scm.com/) and
internet access. The package is not on PyPI yet, so `uvx` installs it straight
from GitHub; the first start takes about 20 seconds while uv builds it.

New to adding a local MCP server? Qontex has step-by-step guides for
[Claude](https://qontex.nl/en/handleidingen/claude/server-op-je-computer) and
[Codex](https://qontex.nl/en/handleidingen/chatgpt/server-op-je-computer).

**Claude Desktop**: add to `claude_desktop_config.json` and restart.

```json
{
  "mcpServers": {
    "vektis": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/pooryam92/vektis-mcp", "vektis-mcp"]
    }
  }
}
```

**Claude Code**:

```sh
claude mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp
```

**Other clients**:

| Client | Setup |
| --- | --- |
| Codex CLI | `codex mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp` |
| Cursor | The same `mcpServers` block as Claude Desktop, in `~/.cursor/mcp.json` |
| ChatGPT | Connects to remote servers only. Run the server over HTTP (below) behind a public HTTPS URL or a Secure MCP Tunnel, then add it under **Plugins → Add custom MCP server**. |

**From a local checkout**:

```sh
git clone https://github.com/pooryam92/vektis-mcp
cd vektis-mcp
uv sync
uv run vektis-mcp
```

In a client config, use `"command": "uv"` with
`"args": ["--directory", "/absolute/path/to/vektis-mcp", "run", "vektis-mcp"]`.
`pip install .` followed by `vektis-mcp`, or `python -m vektis_mcp`, works too.

**Over HTTP** (Streamable HTTP, served at `/mcp`):

```sh
uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp --transport streamable-http --host 127.0.0.1 --port 8000
claude mcp add --transport http vektis http://127.0.0.1:8000/mcp
```

The default bind is `127.0.0.1:8000`. On a loopback bind, a request with a
foreign `Host` header is refused with 421 and one with a foreign `Origin` with
403; a bind to another address such as `0.0.0.0` accepts any `Host`. Behind a tunnel or reverse proxy
that forwards its public hostname, allow it with
`FASTMCP_HTTP_ALLOWED_HOSTS='["mcp.example.com"]'`. Requests that carry an
`Origin` header (browser-based clients) also need that origin allowed, even the
server's own: `FASTMCP_HTTP_ALLOWED_ORIGINS='["https://app.example.com"]'`.
Before exposing the server,
put HTTPS, authentication and request limits in front of it. All HTTP sessions
share one process and one pacer.

### Example prompts

- "Zoek huisartsenpraktijken in Assen."
- "Wat is AGB-code 01000451 en is die nog actief?"
- "Welke zorgverleners werken bij vestiging 71001001?"
- "Geef de contactgegevens en erkenningen van onderneming 01010001."
- "Find dental practices with postcode 9403 and list their KvK-nummer."
- "Which kwalificatie codes exist for zorgsoort 01?"

`plaats` is a substring match, so "Assen" also finds Sassenheim and Wassenaar.
To narrow it, filter on `postcode` (e.g. `9403`, part of Assen) or check
`plaats` in the results.

A typical flow is a search, then `agb_get_record` with the `record_type` from the
result.

## Configuration

All optional, set as environment variables (the `env` block of a client config).

| Variable | Default | Purpose |
| --- | --- | --- |
| `VEKTIS_REQUEST_INTERVAL_SECONDS` | `1.0` | Minimum interval between request starts to vektis.nl, shared by all servers you run on one machine |
| `VEKTIS_HTTP_TIMEOUT_SECONDS` | `20` | Per-request timeout |
| `VEKTIS_TOOL_DEADLINE_SECONDS` | `60` | Budget per search or record probe, including pacing and retries; at least the timeout plus twice the interval (a search is at least three paced requests) |
| `VEKTIS_MAX_RETRIES` | `2` | Retries after the first attempt |
| `VEKTIS_USER_AGENT` | a generic Chrome string | User-Agent sent to Vektis; printable ASCII only |

Bad values stop the server at startup with a one-line error on stderr. By
default the client sends the headers of an ordinary browser visit; set
`VEKTIS_USER_AGENT` to identify your deployment instead.

Command line options: `--transport stdio|streamable-http` (default `stdio`),
`--host`, `--port` and `--log-level` (default `INFO`). Logs always go to stderr
and never contain tool arguments.

## Terminology

| Term | Meaning |
| --- | --- |
| AGB-code | Eight-digit identifier, leading zeros included. People and businesses can share a `01` prefix, so a code alone is not always unique across types. |
| Zorgverlener | An individual care provider (huisarts, tandarts, fysiotherapeut, ...). Search shows initials only and no address. |
| Onderneming | The legal entity: a practice, hospital or company. |
| Vestiging | A location of an onderneming. Its code appears only in the page URL, never on the page itself. |
| Zorgsoort | Two-digit care category, e.g. `01` huisartsen. |
| Kwalificatie | Four-digit qualification under a zorgsoort, e.g. `0101` huisarts. The tables differ per side: under `01`, zorgverleners have `0101` huisarts, organisaties only `0100` Huisartsenpraktijk. Check with `agb_lookup_codes`. |
| Erkenning | A recognition such as a BIG or KvK registration or a WTZA notification. |

## Limitations

- Search results are candidates, not confirmed identities. Use `agb_get_record`
  to read one exact registration.
- The register renders at most 500 rows per search. `source_truncated` in the
  response tells you the cap was hit; narrow the search by zorgsoort, plaats or
  postcode. There is no pagination.
- `plaats` is a substring match ("Assen" also finds Sassenheim and Wassenaar),
  and so is `kvknummer`; `postcode` is a prefix match. Results can include rows
  whose shown address falls outside the location filter, so check the address.
- The register rejects apostrophes, hyphens and accented letters in `plaats`
  and stores official names, so search part of the name: "Hertogenbosch" for
  's-Hertogenbosch, "Leur" for Etten-Leur, "Gravenhage" for Den Haag (which
  finds nothing). A rejection is an input error quoting Vektis's own message.
- Ended registrations are left out of search results unless `include_ended` is
  true; `ended_hidden` counts the ones dropped. An `einddatum` is the last
  registered day, so a row whose einddatum is today or later is still shown.
- A search is at least three live requests (form, POST, redirect) and a record lookup
  one; `agb_get_record` without `record_type` probes up to four URLs. A search
  the source sends back to its form costs one more request to read why; retries
  and at most one session restart can add more; `agb_lookup_codes` and the codes
  resource make none. A site redesign can break parsing; such failures surface
  as `parse_error` tool errors, never as empty results.
- Vektis blocks an IP that sends too many requests, reported as a
  `source_blocked` error. To avoid that, all servers you run on one machine
  share one pace and at most 60 requests per 10 minutes, and after a block they
  all stay silent for 30 minutes. The shared times are in `vektis-mcp/pacing.json`
  in your cache folder (`~/.cache` on Linux, `~/Library/Caches` on macOS,
  `%LOCALAPPDATA%` on Windows). Other machines and containers on the same IP are
  not counted.
- The register contains names and contact details of care professionals. Use
  the data within Vektis's terms of use and applicable privacy law.
- Only the AGB-register is covered today. Other public Vektis sources are listed
  in [ROADMAP.md](ROADMAP.md).

## Development

```sh
uv sync
uv run pytest -q                  # fully offline, against synthetic fixtures
uv run ruff check && uv run ruff format
```

Run the real server against the test fixtures instead of Vektis (checkout only;
pacing off, fetch time frozen; the served codes are listed in
`tests/mock_vektis.py`):

```sh
uv run python -m tests.mock_vektis
uv run python -m tests.mock_vektis --transport streamable-http --port 8000
npx @modelcontextprotocol/inspector uv run python -m tests.mock_vektis
```

`tests/snapshots` holds the wire output of every tool, resource and error case.
After an intended change to the MCP surface, regenerate them with
`VEKTIS_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_snapshots.py` and review the
diff.

How the server is built is described in
[docs/architecture.md](docs/architecture.md); how the live site behaves in
[docs/agb-source-notes.md](docs/agb-source-notes.md).

## License

MIT for the code, see [LICENSE](LICENSE). The register data belongs to Vektis
and is subject to the terms of use on vektis.nl.

## See also

Vektis MCP is [listed on Qontex](https://qontex.nl/en/uitbreiding/vektis-mcp),
where you can find more Dutch extensions for Claude and ChatGPT.
