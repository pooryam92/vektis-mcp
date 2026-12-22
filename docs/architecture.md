# Architecture

How the server is built and why. For what the tools return, see
[tools.md](tools.md); for what the live source does, see
[agb-source-notes.md](agb-source-notes.md).

## In one paragraph

A [FastMCP 4](https://gofastmcp.com) server exposes four AGB tools and one
resource template, over stdio by default or Streamable HTTP. A small async
`httpx` client opens a fresh session per call, a pacer shared between processes
spaces the requests, pure `selectolax` parsers read the HTML, and a service layer
builds typed Pydantic responses. There is no database, cache, background
harvester or browser: each tool call is one live round trip to vektis.nl.

## Components

```mermaid
flowchart TD
    Local[Local MCP client] -->|stdio subprocess| Tools[server.py: FastMCP tools]
    Remote[HTTP MCP client] -->|Streamable HTTP /mcp| Tools
    Tools --> Service[agb/service.py: validate, orchestrate, assemble]
    Service --> Codes[codes.py + data/codes.json]
    Tools -->|agb_lookup_codes, codes resource| Codes
    Service --> Client[agb/client.py: session, CSRF, pacing, retries]
    Client -->|form GET, search POST, detail GET| Vektis[vektis.nl/agb-register]
    Client -->|SourcePage: html, url, fetched_at| Service
    Service --> Parsers[agb/parsers.py: pure HTML parsing]
    Parsers --> Service
    Service --> Models[models.py: typed responses]
    Settings[settings.py] --> Client
```

The lifespan runs once per server process and builds validated `Settings`, one
`Pacer` and one `AgbService`, shared by every session. Nothing is created at
import time, so importing `vektis_mcp.server` never touches the network. Tools
reach the service through `ctx.lifespan_context`.

`cli.main()` validates the settings first (a bad `VEKTIS_*` value is one line on
stderr and exit status 2), sets up logging and runs the chosen transport.

### HTTP

Streamable HTTP is served at `/mcp`, on `127.0.0.1:8000` unless `--host` and
`--port` say otherwise. On a loopback bind FastMCP refuses a foreign `Host` with
421 and a foreign `Origin` with 403; a bind to another address, such as
`0.0.0.0`, accepts any `Host`. Behind a tunnel or reverse proxy, allow the public
hostname with `FASTMCP_HTTP_ALLOWED_HOSTS='["mcp.example.com"]'`, and for
browser-based clients their origin, even the server's own, with
`FASTMCP_HTTP_ALLOWED_ORIGINS='["https://app.example.com"]'`. Before exposing the
server, put HTTPS, authentication and request limits in front of it.

## Code layout

```text
vektis_mcp/
  server.py      # MCP surface: tool schemas, lifespan, error translation, validation middleware
  cli.py         # vektis-mcp console script: settings check, stderr logging, transport
  models.py      # public Pydantic response models (Dutch field names, as on the site)
  codes.py       # zorgsoort / kwalificatie tables, validation, lookup
  text.py        # invisible-character cleanup
  settings.py    # VEKTIS_* environment variables, validated by cli.main() before startup
  data/codes.json
  agb/
    client.py    # AgbClient: paced, bounded, transaction-scoped source access
    pacing.py    # Pacer: minimum interval between request starts in one process
    shared_pacing.py # SharedPacer: the same across processes, plus the pause after a block
    parsers.py   # parse_search, parse_record_identity, parse_record
    service.py   # AgbService: search and get_record orchestration
    slugs.py     # vestiging URL slug = hex(base64(code))
    constants.py # source URLs, 500-row render cap, 8-digit code length
    errors.py    # InvalidInput, SourceUnavailable, SourceBlocked, ParseError
    types.py     # SearchCriteria, SourcePage, ParsedSearchPage, RecordIdentity
tests/
  fixtures/agb/  # synthetic HTML with fake identities (see its README)
  mock_vektis.py # the real CLI with Vektis replaced by the fixtures
  snapshots/     # wire output of every tool, resource and error case
```

Layer rules: the client does I/O and nothing else; the parsers do no I/O and no
clock; the service is the only layer that knows both the public contract and the
source's quirks; the server module only normalizes input and translates errors.

## Search

The client fetches the form for its cookies and `_token`, posts the criteria and
follows the redirect to the results, all in one fresh session. The service then
parses, dedupes, drops ended rows and slices to `limit`.

Input mapping, verified live:

| Tool input | Sent as |
| --- | --- |
| individual search | `zorgpartijtype=zorgverlener` |
| organisation search | `zorgpartijtype=onderneming,vestiging` |
| `query` | `agbcode` (digits match the code as a substring, letters match the name) |
| `zorgsoort` | `zorgsoort`, one value |
| `kwalificaties` | repeated `kwalificaties[]` keys |
| `plaats`, `postcode`, `kvknummer` | organisation side only; `plaats` and `kvknummer` are substring matches, `postcode` a prefix |
| `include_ended`, `limit` | applied locally after parsing; never sent upstream |

Input is validated before any I/O, after dropping invisible format characters
(zero-width spaces, BOM, word joiners). Postcodes are upper-cased with spaces
removed.

Rows are deduplicated on `(record_type, agbcode)` in source order, ended rows are
dropped unless `include_ended`, and the rest is sliced to `limit`. `has_more` is
true only for rows the server saw and dropped at the limit. `source_truncated` is
true when the page carries the `#500PlusAlert` marker or its count exceeds a
full-cap page. Below the cap, a count that disagrees with the rendered rows is a
parse error, and zero results require the source's own "geen resultaten" page.

## Exact records

`agb_get_record` never goes through search, because an onderneming code also
matches its vestigingen there. It probes detail URLs directly:

- `zorgverlener-<code>`
- `onderneming-<code>`
- `vestiging-<code>`, then `vestiging-<hex(base64(code))>` only after a
  recognized absence of the plain form

With `record_type` only that type is probed; without it all three are, one after
another, so a lookup costs at most four requests before retries. A recognized 404
is absence for that URL only; a page whose type and code verify against the
request is a match; anything else raises and is never read as absence. Matches
are deduplicated and mapped to `found`, `not_found` or `ambiguous`. Sections are
parsed from the page already in hand, each within its own container, so nested
tables and the mobile-only duplicate relation card cannot leak rows.

A vestiging page never displays its own code, so its identity comes from the
requested URL plus the page's type markers. A zorgverlener page has an empty
`h1`, so its name comes from Basisregistratie.

`agb_lookup_codes` and the `vektis://codes/{side}` resource read only the bundled
JSON, extracted from the search form's qualification table.

## Pacing, retries, errors

- **Pacer**: every stdio client starts its own process, so `SharedPacer` keeps the
  last request time in `pacing.json` in the user's cache folder (timestamps
  only). A caller claims the next slot under a file lock and sleeps without it,
  so a slow response never blocks others. Every request counts, redirects and
  probes included. A slot past the deadline is refused at once as
  `SourceUnavailable`. If the file cannot be used, pacing holds per process.
- **Transactions**: every search or fetch opens its own `httpx.AsyncClient`,
  closed on success, failure and cancellation, so cookies and the CSRF token
  never outlive the call. Redirects are followed by hand, at most three hops,
  each checked to be HTTPS on the Vektis host before I/O.
- **Session expiry** (`419`, `403` with Laravel's "Page Expired" body, or a
  redirect back to the search form): the transaction restarts once with a fresh
  client. A rejected field also redirects to the form, so the form is read once
  more first: an input marked `is-invalid` is an `InvalidInput` naming the
  argument and quoting the source, with no restart.
- **Retries**: transport errors, `429` and `500/502/503/504` retry with
  exponential backoff plus jitter, honouring a delta-seconds `Retry-After`, up to
  `VEKTIS_MAX_RETRIES`. Each search or record probe, pacing included, fits inside
  its own `VEKTIS_TOOL_DEADLINE_SECONDS`.
- **Blocks**: any other `403`, a challenge page, or Vektis's `200` "foutcode 606"
  page is `SourceBlocked` and is never retried. For 30 minutes after it, every
  process answers `SourceBlocked` without sending anything.
- **Translation**: the server runs with `mask_error_details=True`, so only
  expected failures, raised as `ToolError` or `ResourceError`, reach the client
  with their message. A small middleware rewrites schema validation failures into
  one plain line per argument. The formats are in [tools.md](tools.md#errors).
- **Logging**: everything goes to stderr, since stdout carries the protocol on
  stdio. The client and service log operation, step, attempt, status, latency and
  row counts, never query text, names, cookies, tokens or HTML. `httpx` and
  `httpcore` stay at WARNING because they log request URLs; `fastmcp` and `mcp`
  never go below INFO because they log tool arguments at DEBUG.

## Testing

The suite is fully offline. `server.configure(transport, now=..., pacing_file=...)`
hands the lifespan an `httpx` transport, a fetch clock and optionally a pacing
file (without one, pacing stays in the process), so the production code runs
against fixture HTML. Clock and sleep are injectable through the pacer, so
pacing, backoff and deadlines are tested without real time.

| Layer | Tests |
| --- | --- |
| Parsers, client, pacing, service, codes, settings, CLI | `test_agb_parsers.py`, `test_agb_client.py`, `test_shared_pacing.py`, `test_agb_service.py`, `test_codes.py`, `test_settings.py`, `test_cli.py` |
| The FastMCP server through FastMCP's in-memory client | `test_server.py` |
| The real CLI as a subprocess, over stdio and Streamable HTTP | `test_transports.py` |
| Wire output, recorded as raw JSON-RPC over stdio | `test_snapshots.py`, `snapshots/` |
| The mock's fixture router, which must never reach Vektis | `test_mock_vektis.py` |

`uv run python -m tests.mock_vektis` runs the production CLI with Vektis replaced
by the fixtures; it takes the same options. After an intended change to the MCP
surface, regenerate the snapshots with
`VEKTIS_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_snapshots.py` and review the
diff. Live checks against vektis.nl are run by hand and stay outside CI.

## Open points

- A `BIG-nummer` label on an erkenning card is assumed by analogy with the
  observed `KvK-nummer`; the parser keys on "the label that is not Start or
  Einde".
