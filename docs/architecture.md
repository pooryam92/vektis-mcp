# Architecture

How the server is built and why. For what the tools return, see
[tools.md](tools.md); for what the live source does, see
[agb-source-notes.md](agb-source-notes.md).

## In one paragraph

A [FastMCP 4](https://gofastmcp.com) server (`fastmcp>=4.2.10,<5`) exposes four
AGB tools and one resource template. Stdio is the default transport; Streamable
HTTP is opt-in. Every network call goes through a small async `httpx` client that opens a fresh,
transaction-scoped session per call, a pacer shared between processes that spaces request
starts, pure HTML parsers built on `selectolax`, and a service layer that turns
parsed pages into typed Pydantic responses. There is no database, cache,
background harvester or browser runtime: each tool call is one live, paced
round trip to vektis.nl.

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

The lifespan runs once per server process. It builds validated `Settings`, one
`Pacer` and one `AgbService`, and every session shares them, on stdio and on
HTTP alike; the pacer in turn shares its schedule with other server processes. Nothing is
created at import time, so importing `vektis_mcp.server` never touches the
network. Tools reach the service through `ctx.lifespan_context`.

`cli.main()` validates the settings before the server starts (a bad `VEKTIS_*`
value is one line on stderr and exit status 2), sets up logging and runs the
chosen transport. Streamable HTTP is served at `/mcp` and no banner is printed.
FastMCP guards the `Host` and `Origin` headers itself when the server binds to a
loopback address (a foreign `Host` gets `421`); a bind to another address, such
as `0.0.0.0`, has no such guard.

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
    shared_pacing.py # SharedPacer: the same across processes, plus the cap and the pause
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

```mermaid
sequenceDiagram
    participant T as tool
    participant S as AgbService
    participant C as AgbClient
    participant V as vektis.nl
    T->>S: criteria + limit
    S->>S: normalize, validate codes and sides
    S->>C: search(criteria)
    Note over C: fresh httpx.AsyncClient for this transaction
    C->>V: paced GET /agb-register/zoeken
    V-->>C: cookies + _token
    C->>V: paced POST /agb-register/zoeken/resultaten
    V-->>C: 302
    C->>V: paced GET (bounded, host-checked)
    V-->>C: results HTML
    Note over C: close client
    C-->>S: SourcePage
    S->>S: parse, dedupe, drop ended rows, slice to limit
    S-->>T: SearchResponse
```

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

Validation happens before any I/O: unknown codes, location filters on the
individual side, an empty individual query and an organisation search with no
criterion are all input errors. Invisible format characters (zero-width
spaces, BOM, word joiners) are dropped first, so a query of only those is empty.
Postcodes are upper-cased with spaces removed.

Result semantics: rows are deduplicated on `(record_type, agbcode)` in source
order, ended rows are dropped unless `include_ended`, and the remainder is sliced
to `limit`. `has_more` is true only for rows the server actually saw and dropped
at the limit. `source_truncated` is true when the page carries the explicit
`#500PlusAlert` marker, or as a fallback when the source count exceeds a
full-cap page. Below the cap a count that disagrees with the rendered rows is a
parse error, and zero results require the source's own "geen resultaten" page.
Unknown HTML is never an empty result.

## Exact records

`agb_get_record` never goes through search, because an onderneming code also
matches its vestigingen there. It probes detail URLs directly:

- `zorgverlener-<code>`
- `onderneming-<code>`
- `vestiging-<code>`, then `vestiging-<hex(base64(code))>` only after a
  recognized absence of the plain form

With `record_type` only that type is probed; without it all three are, one after
another through the pacer, so a lookup costs at most four requests before retries.
A probe answers one of three ways: a recognized 404 is absence for that URL only;
a page whose type and code verify against the request is a match; anything else
(network failure, block, unrecognized page, identity mismatch) raises and can
never be read as absence or as a unique match. Matches are deduplicated and
mapped to `found`, `not_found` or `ambiguous`. Sections are parsed from the page
already in hand, scoped per section container so nested tables and the
mobile-only duplicate relation card cannot leak rows.

Two source facts shape identity checks: a vestiging page never displays its own
code, so its identity comes from the requested URL plus the page's type markers,
and a zorgverlener page has an empty `h1`, so its name comes from
Basisregistratie.

`agb_lookup_codes` and the `vektis://codes/{side}` resource read only the
bundled JSON, extracted from the search form's inline qualification table.

## Pacing, retries, errors

- **Pacer**: one schedule for all server processes of a user on a machine, since
  every stdio client starts its own process. `SharedPacer` keeps recent request
  times in `pacing.json` in the user's cache folder (timestamps only). A caller
  claims the next slot under a file lock and sleeps without it, so a slow
  response never blocks others. Slots are at least the interval apart and at most
  60 per 10 minutes; a slot that would fall past the deadline is refused at once
  as `SourceUnavailable`. Applies to every request, including redirects and
  probes. If the file cannot be used, the same limits hold per process.
- **Transactions**: every search or fetch opens its own `httpx.AsyncClient` with
  `follow_redirects=False`, closed on success, failure and cancellation. Cookies
  and the CSRF token never outlive the call. Redirects are followed by hand, at
  most three hops, and every URL is checked to be HTTPS on the Vektis host before
  I/O.
- **Session expiry** (`419`, or `403` with Laravel's "Page Expired" body, or a
  redirect back to the search form): the transaction restarts once with a fresh
  client. Laravel's server-side validation also redirects the POST to the form,
  so the form is read once more first: an input marked `is-invalid` is an
  `InvalidInput` naming the argument and quoting the source's feedback, with no
  restart.
- **Retries**: transport errors, `429` and `500/502/503/504` retry with
  exponential backoff plus jitter, honouring a delta-seconds `Retry-After`, up to
  `VEKTIS_MAX_RETRIES`. Each search or record probe, pacer waits included, fits
  inside its own `VEKTIS_TOOL_DEADLINE_SECONDS`; `agb_get_record` without
  `record_type` runs up to four probes.
- **Blocks**: any other `403`, a challenge page, or Vektis's `200` "foutcode 606"
  page is `SourceBlocked` and is never retried. It also pauses the shared
  schedule: for 30 minutes every process answers `SourceBlocked` without sending
  anything.
- **Translation**: the server runs with `mask_error_details=True`. Expected
  failures are raised as FastMCP `ToolError` (or `ResourceError` for the codes
  resource), whose message reaches the client as is: `InvalidInput` keeps its
  message; `SourceUnavailable`, `SourceBlocked` and `ParseError` are prefixed
  `source_unavailable:`, `source_blocked:` or `parse_error:`. Any other
  exception is masked as `Error calling tool '<name>'`. A small middleware
  rewrites schema validation failures into one plain line per argument
  (`Invalid arguments for agb_get_record: agbcode must be exactly eight digits
  ...`). Unknown arguments are rejected the same way; the input schemas
  declare `additionalProperties: false`. No failure is ever reported as an empty result or a
  `not_found` record.
- **Logging**: everything goes to stderr, since stdout carries the protocol on
  stdio. The client and service log operation, step, attempt, status, latency
  and row counts, never query text, names, cookies, tokens or HTML. `httpx` and
  `httpcore` are held at WARNING because they log request URLs, and the
  `fastmcp` and `mcp` loggers never go below INFO because they log tool
  arguments at DEBUG.

## Testing

The suite is fully offline. `AgbClient` accepts an `httpx` transport, and
`server.configure(transport, now=..., pacing_file=...)` hands the lifespan a
transport, a fetch clock and optionally a pacing file (without one, pacing stays
in the process), so the production client, pacer, parsers and tools run against
fixture HTML. Clock and sleep are injectable through the pacer, so pacing,
backoff and deadlines are tested without real time.

| Layer | Tests |
| --- | --- |
| Parsers, client, pacing, service, codes, settings, CLI | `test_agb_parsers.py`, `test_agb_client.py`, `test_shared_pacing.py`, `test_agb_service.py`, `test_codes.py`, `test_settings.py`, `test_cli.py` |
| The FastMCP server through FastMCP's in-memory client | `test_server.py` |
| The real CLI as a subprocess, over stdio and Streamable HTTP | `test_transports.py` |
| Wire output, recorded as raw JSON-RPC over stdio | `test_snapshots.py`, `snapshots/` |
| The mock's fixture router, which must never reach Vektis | `test_mock_vektis.py` |

`tests/mock_vektis.py` is the production CLI with Vektis replaced by the
fixtures (pacing off, fetch time frozen; its docstring lists the codes it
serves). The transport and snapshot tests run it as a subprocess, and it can be
started by hand with `uv run python -m tests.mock_vektis`. Regenerate snapshots
after an intended change with
`VEKTIS_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_snapshots.py`. Live checks
against vektis.nl are run by hand and stay outside CI.

## Open points

- A `BIG-nummer` label on an erkenning card is assumed by analogy with the
  observed `KvK-nummer`; the parser keys on "the label that is not Start or
  Einde".
