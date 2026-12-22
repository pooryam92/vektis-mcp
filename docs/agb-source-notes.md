# AGB source notes

What the public register at `https://www.vektis.nl/agb-register/` does, as
observed live on 2026-09-12 (27 requests, single-threaded, ≥ 2 s apart) unless
marked otherwise. Read this first when the site changes. Selectors and markup
details are in `vektis_mcp/agb/parsers.py` and `client.py`, and
[architecture.md](architecture.md) describes what was built. Raw responses hold personal data
and stay out of the repository; `tests/fixtures/agb/` has synthetic reductions.

## Access

- **Stack:** a Laravel site. Sessions use the `XSRF-TOKEN` and `vektis_session`
  cookies, valid for 2 hours.
- **reCAPTCHA:** v3 is mounted on the search form but not enforced;
  `g-recaptcha-response` can be omitted.
- **robots.txt:** allows everything for `User-agent: *`. A second group (GPTBot,
  ClaudeBot, CCBot, PerplexityBot and others) is disallowed from exactly the
  paths this server uses: search results and the `zorgverlener-`,
  `onderneming-` and `vestiging-` record pages.
- **Blocking:** too many requests in a short window is the likely trigger, not the
  total. On 2026-12-19 up to three server processes ran at once, each with its own
  pace, and after roughly 100–150 requests in ten minutes the IP was blocked. On
  2026-12-22 a single client at one request per second made about 600 requests in
  20 minutes without a block. A burst was never tested on its own.
- **Block page** (2026-12-19): every URL answers `200` with the normal site layout and the
  heading "Er is een onverwachte fout opgetreden (foutcode 606)", still in place
  more than 30 minutes later. It carries fresh Laravel cookies, so the app itself
  serves it, not a firewall in front.

## Search

- **Flow:** `GET /agb-register/zoeken` for the CSRF token and cookies, then
  `POST …/zoeken/resultaten` (always a `302`), then `GET` the redirect, which
  renders the results. The query lives in the session, so the cookies must carry
  over. A stale token gives Laravel's `419` "Page Expired".
- **CSRF token:** use the form's `_token` input, not the `<meta name="csrf-token">`
  in `<head>`, which holds a different value.
- **Two `zorgsoort` selects** share the name (people and organisations); send
  exactly one value.
- **`kwalificaties[]`:** a repeated bracketed key, not comma-joined. Several
  values are OR-ed: plaats Sassenheim gave 16 results for `0100`, 14 for `0400`
  and 30 for both (2026-12-19).
- **`plaats`** is a case-insensitive substring match: "Assen" also returned
  Wassenaar, Sassenheim, Assendelft, Vaassen and Assenede (Belgium).
  **`postcode`** is a prefix match. **`kvknummer`** is a substring match: the
  full 8-digit number, a 7-digit prefix and the number minus its first digit
  each returned only the onderneming, not its vestiging (2026-12-19).
- **Server-side validation (2026-12-19):** `plaats` values "'s-Hertogenbosch",
  "Etten-Leur" and "Damwâld" were rejected although the form's own `pattern`
  allows them. The POST answers `302` back to the form, as an expired session
  does, but a `GET` of the form then shows the rejected input with the class
  `is-invalid`, followed by a `div.invalid-feedback` "Het veld plaats bevat een
  ongeldig formaat.". Every input carries `data-error-class="is-invalid"` and a
  static feedback text, so only the class token counts. Plain-ASCII parts of the
  name work. "Den Haag" is accepted but finds nothing: places carry their official
  names, so "Gravenhage" works. The zorgverlener `query` accepts "Müller" and
  "D'Hondt".
- **Location filters** exist only on the organisation tab. Whether the source
  honours them on a people search isn't verified.
- **Search text:** digits match the AGB-code as a substring, and letters match
  the name.
- **Render cap:** at most **500 rows**. Above that the page shows an explicit
  marker, "Er zijn meer dan 500 resultaten", and the count heading has the full
  number with no thousands separator.
- **Empty result:** only a "zoekopdracht leverde geen resultaten op" alert, with
  no table and no count.
- **The results table's footer** holds per-column filter inputs, so parse
  `tbody` rows only.
- **Record type** is in a `data-search` attribute; the cell's text is just an
  icon.
- **Vestiging rows** show `-` as the AGB-code. Their code is only in the link,
  encoded as `vestiging-<hex(base64(code))>`.

## Record pages

- **Sessionless:** a plain `GET`, with no form or cookies needed.
- **Unknown and wrong-type codes** both give the same plain `404` page, so
  finding the type of a bare code takes one request per candidate type.
- **Vestigingen** answer on both `vestiging-<digits>` and the encoded slug, with
  no redirect either way, so three candidate URLs cover every type. The page
  never shows the vestiging's own code (the header says `-`), so its identity
  comes from the requested URL.
- **Names:** a zorgverlener page has an empty `h1`; the name is in
  Basisregistratie.
- **Status:** an ended registration shows a "Deze AGB-code is beëindigd" banner
  and an Einde date in the header.
- **Header label:** the right-hand header column is labelled "Organisatie" on
  every type, so don't use it to tell types apart.
- **Contactgegevens** never appear on zorgverlener pages. On organisations,
  addresses are `<br>`-separated lines.
- **Erkenningen** carry an optional number column. `KvK-nummer` was seen, on
  "Inschrijving handelsregister"; a `BIG-nummer` label is assumed by analogy and
  not verified.
- **Relations:**
  - Each relation is a table identified by its exact hidden caption. The three
    onderneming tables share one page block, so scope by caption, never "all
    rows in the block".
  - A pharmacy's vestiging has a "Heeft beherend apotheker" table, with the same
    columns as "Werkzaam als zorgverlener" (seen 2026-12-22). Its Zorgaanbod cell
    only says "Apothekers", so the parser sets `rol` to "Beherend apotheker".
  - On a vestiging page the parent-onderneming relation is rendered twice
    (mobile card and desktop table); parse only the table.
  - An empty relation is a table with an empty-state caption, for example "Bij
    deze onderneming werken geen zorgverleners" (seen 2026-12-19). Other
    empty-state captions are assumed to follow the same wording.
- **Empty vs absent sections:** a section heading with no rows means empty; no
  heading means absent. A present-but-empty section wasn't observed live.

## Open questions

- Whether `plaats`, `postcode` and `kvknummer` work on a people search.
- The exact threshold, window and duration of the "foutcode 606" block.
- The markup of empty-state captions other than the zorgverleners one, and of
  the relation address cell.
