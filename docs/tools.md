# Tool reference

The contract an MCP client can rely on. Schemas are defined in
`vektis_mcp/models.py` and the tool signatures in `vektis_mcp/server.py`.
Field names follow the register's own Dutch labels. Codes are strings so leading
zeros survive. Every tool declares an output schema and returns its result as
structured content, with the same JSON as text.

| Tool | Title | Annotations |
| --- | --- | --- |
| `agb_search_zorgverleners` | Search zorgverleners | read-only, idempotent, open world |
| `agb_search_organisaties` | Search organisaties | read-only, idempotent, open world |
| `agb_get_record` | Get AGB record | read-only, idempotent, open world |
| `agb_lookup_codes` | Look up filter codes | read-only, idempotent, offline (`openWorldHint: false`) |

## Errors

Every failure is an MCP tool error (`isError: true`), never an empty result or a
`not_found` record. The message is the error text alone, with no tool-name
prefix.

- **Schema failures** (wrong type, pattern, range, unknown argument) read
  `Invalid arguments for <tool>: ` followed by one plain line per argument, e.g.
  `Invalid arguments for agb_get_record: agbcode must be exactly eight digits,
  leading zeros included, e.g. '01000451' (got '1000451')`. Input schemas set
  `additionalProperties: false`.
- **Other input errors** are the bare message, e.g. `Unknown kwalificatie codes
  for zorgverlener: 9999.` That includes a value Vektis's own form validation
  rejects: `Vektis rejected plaats: 'Het veld plaats bevat een ongeldig
  formaat.'` followed by a hint. It names the argument and quotes the source,
  never the value. The register rejects apostrophes, hyphens and accented
  letters in `plaats`; search part of the name instead ("Hertogenbosch").
- **Source failures** are prefixed so a client can tell them apart without
  parsing prose:

| Prefix | Meaning |
| --- | --- |
| `source_unavailable:` | Network failure, timeout, exhausted retries, the deadline, or too many requests already waiting on this machine (the message says how long to wait) |
| `source_blocked:` | The source answered 403, a challenge page, or Vektis's "foutcode 606" page (HTTP 200 to a blocked IP). Never retried; for 30 minutes after it, calls get this error without a request being sent. |
| `parse_error:` | The page was fetched but not understood, or its identity did not match. In `agb_get_record` it names the failing section; retry without that section to read the rest. |

- **Unexpected server errors** are masked as `Error calling tool '<tool>'`;
  details stay in the server log.

## `agb_search_zorgverleners`

```text
agb_search_zorgverleners(query, zorgsoort?, kwalificaties?, include_ended=false, limit=25)
```

Searches individual care providers. `query` is required: digits match the
AGB-code as a substring, letters match the name. `zorgsoort` is a two-digit code
from the zorgverlener table (the enum on the tool lists every code with its
label). `kwalificaties` is a list of four-digit codes, validated against the
side and, when given, the zorgsoort; several match any of them.

## `agb_search_organisaties`

```text
agb_search_organisaties(query?, plaats?, postcode?, kvknummer?, zorgsoort?, kwalificaties?, include_ended=false, limit=25)
```

Searches ondernemingen and vestigingen. At least one of `query`, `plaats`,
`postcode`, `kvknummer`, `zorgsoort` or `kwalificaties` must be non-empty;
`include_ended` and `limit` do not count. `plaats` matches as a case-insensitive
substring on the source, so "Assen" also matches Sassenheim and Wassenaar.
`postcode` is a prefix match, four digits optionally followed by two letters, normalized to
upper case without a space. `kvknummer` is up to twelve digits, matched as a
substring.

Results carry no KvK-nummer, telefoon or e-mail. Read those with
`agb_get_record`: the KvK-nummer is the `nummer` of the erkenning "Inschrijving
handelsregister"; telefoon and e-mail are in `contact`.

## Search response

Both search tools return the same shape:

| Field | Meaning |
| --- | --- |
| `results` | Candidates, not confirmed identities. Each has `record_type`, `naam`, `agbcode`, `adres`, `postcode`, `plaats`, `einddatum` and `source_url`. Names of individuals are initials only. |
| `returned_count` | Rows returned after local filtering and the limit |
| `source_total` | The source's own match count before local filtering. `0` for its "geen resultaten" page, null when the page had no count. |
| `ended_hidden` | Rows dropped because their `einddatum` has passed (it is the last registered day, so a future or today's date is still active) and `include_ended` is false. `results: []` with `ended_hidden: 1` means the only match has ended. With `source_truncated`, it counts only the rendered rows. |
| `applied_filters` | The normalized inputs that were actually sent. Only organisation search has `plaats`, `postcode` and `kvknummer`. |
| `has_more` | More matching rows were seen and dropped at `limit` |
| `source_truncated` | The source's 500-row render cap hid matches that were never seen. Narrow the search. |

Neither flag implies pagination; there is none. `limit` ranges from 1 to 500.
Location filters apply only to organisations. A text value the source leaves
blank (a row's `adres`, `postcode`, `plaats` or `einddatum`) is an empty string
`""`, never null; the same holds in records (`status.einde`, a relation's `rol`
and `adres`, an erkenning's `nummer`).

## `agb_get_record`

```text
agb_get_record(agbcode, record_type?, sections?)
```

Looks up one exact registration by its eight-digit code. `record_type` is
`zorgverlener`, `onderneming` or `vestiging`; pass the value from search. When
omitted, every type is probed and the response never silently picks the first
match.

| `outcome` | `record` | `candidates` |
| --- | --- | --- |
| `found` | the record | empty |
| `not_found` | null | empty |
| `ambiguous` | null | one entry per matching type; retry with `record_type` |

`sections` selects detail sections: `basisregistratie`, `contact`,
`kwalificaties`, `erkenningen`, `relaties`. Omitted means basisregistratie and
kwalificaties; an empty list means identity and status only. All sections come
from one page, so asking for more costs no extra requests.

| Section | Holds |
| --- | --- |
| `basisregistratie` | `naam`, `handelsnamen`; for people also `geboortenaam`, `geslacht`, `academische_titel` |
| `contact` | `adressen`, `telefoon`, `email`. Organisations only; listed in `unavailable_sections` for a zorgverlener. |
| `kwalificaties` | `code`, `naam`, `start`, `einde` |
| `erkenningen` | `naam`, `nummer`, `start`, `einde`, e.g. BIG-registratie, Inschrijving handelsregister (the KvK-nummer), WTZA meldplicht, RIBIZ Fysiotherapeuten. `nummer` is `""` when the card shows none. |
| `relaties` | linked `zorgverleners`, `vestigingen`, `ondernemingen`, `arbeidsrelaties`, and for a vestiging its current parent `onderneming` |

Each relation has `naam`, `agbcode`, `rol`, `adres` (only on an onderneming's
vestigingen, as `straat, postcode plaats`), `start`, `einde` and `beeindigd`
(true when `einde` is before the Dutch date of retrieval: `einde` is the last
day a relation holds). Ended relations are listed too. A relation with no
entries is an empty list. A vestiging's `onderneming` is the parent in effect on
the retrieval date: an announced successor (a future `start`) counts only once
it starts, and of several in effect the latest to start wins. If every parent
has ended it is the one that ended last.

A found record always carries `record_type`, `agbcode`, `naam`, `status`
(`start`, `einde`, `beeindigd`), `source_url`, a timezone-aware `retrieved_at`,
`requested_sections` and `unavailable_sections`. Section fields are null when
not requested or unavailable. `unavailable_sections` lists requested sections
with a known expected absence; today that is `contact` on individual providers.
Any other missing requested section is a `parse_error`, because a renamed or
removed section cannot be told apart from missing data. An empty list in an
available section means no entries. `retrieved_at` is when the page was fetched,
not when the register was updated.

## `agb_lookup_codes`

```text
agb_lookup_codes(entity_kind, zorgsoort?, query?)
```

Reads the bundled code tables; no network. `entity_kind` is `zorgverlener` or
`organisatie`.

| Inputs | Result |
| --- | --- |
| none | all zorgsoorten |
| `zorgsoort` | its kwalificaties |
| `query` | zorgsoorten and kwalificaties whose code or label contains it, case-insensitive |
| both | kwalificaties under that zorgsoort matching the query |

Each match has `kind`, `code`, `naam` and `parent_code` (null for a zorgsoort).
An unknown `zorgsoort` is an input error; an unmatched query returns an empty
list.

## Resource `vektis://codes/{side}`

Resource template titled "Zorgsoort and kwalificatie codes", MIME type
`application/json`. Returns the full code table for one side (`zorgverlener` or
`organisatie`), the same data the lookup tool reads: an object keyed by
zorgsoort code, each with `naam` and `kwalificaties` (code to label). An unknown
side is a JSON-RPC error `-32603` whose message is the bare input error, e.g.
`Unknown entity_kind 'ziekenhuis'; expected zorgverlener or organisatie.`
