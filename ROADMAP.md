# Roadmap

## Now: AGB-register — done

All four tools are implemented and covered by an offline test suite; see the
[architecture](docs/architecture.md) and the live
[source notes](docs/agb-source-notes.md).

- `agb_search_zorgverleners`, `agb_search_organisaties` — paced source client, hardened row parser, render-cap and ended-record handling.
- `agb_get_record` — direct detail probes with verified page identity, recognized absence, cross-type ambiguity and section selection for zorgverlener, onderneming and vestiging.
- `agb_lookup_codes` — zorgsoorten and kwalificaties by code or label from `data/codes.json`, no network.
- Stdio by default, Streamable HTTP on request, settings validated at startup.

Open follow-up: run the periodic live smoke check that is deliberately outside CI.

Idea, not started: `agb_verify`, which answers whether an AGB-code was valid on
a date, optionally for a kwalificatie and a practice. It would give ja / nee /
onzeker per check with a reason, built on `agb_get_record`, with no new source
and no extra requests.

## Next: other public Vektis sources

Ranked by value and effort. All verified public, no account needed.

| Tool | Source | Params | Notes |
| --- | --- | --- | --- |
| `zorgaanbod_stats` | [zorgaanbod/dashboard](https://www.vektis.nl/zorgaanbod/dashboard) | `zorgtype`, `gemeente` | Vestigingen and zorgverleners per gemeente and landelijk, with peildatum. Plain GET, e.g. `?zorgtype=Huisartsen:huisarts&locatietype=Gemeenten:assen`. Bracketed array params return a 500. |
| `tog_tarief` | [TOG-webzoeker](https://www.vektis.nl/tog/zoeken) | `declaratiecode`, `peildatum`, `agbcode?` | Tariff, description and codelijst for a prestatiecode. `tog.vektis.nl` no longer resolves (checked 2026-12-19). Same pattern as AGB: CSRF `_token` from the form, then POST `/tog/zoeken/filter` with `AGBCode`, `DeclaratieCode`, `Peildatum`; the response is JSON with a `resultsHtml` table. One row per codelijst (code `1000` hits 065, 070 and 073), each with kenmerk, tariefsoort, bedrag and periode. A "vrij tarief" shows as € 0,00, so always return the tariefsoort. Search with an AGB-code not tried yet. |
| `prestatiecode_zoek` | [TOG prestatiecodelijsten](https://www.vektis.nl/tog/prestatiecodelijsten) | `lijst`, `query` | Moved with TOG to vektis.nl; format not checked since the move (was one xlsx per list: 008 huisartsen, 010 mondzorg, 012 paramedie, ...). Download and cache. |
| `uzovi_zoek`, `uzovi_get` | [uzovi-register](https://www.vektis.nl/uzovi-register) | `query`, `rol?`, `include_ended?` / `code` | Single xlsx with insurers, labels, relaties and concerns. Updated a few times a year. |
| `codelijst_get`, `codelijst_zoek` | [standaardisatie/coderegister](https://www.vektis.nl/standaardisatie/coderegister) | `id` / `query` | `/codelijsten` now redirects here. The index links ~280 lists (CL0001-VEKT, COD016-VEKT, ...). Each list page is one server-rendered table: Code, Betekenis, Toelichting, Datum ingang, Datum expiratie. No form or session; pages are 500–600 KB, so cache in memory. |
| `zvw_kosten` | [open databestanden](https://www.vektis.nl/zorgprisma/open-databestanden) | `jaar`, `niveau`, `gemeente` or `pc3` | CSV per year 2011–2024, costs per category by gender and age. Non-commercial use, cite Vektis. |
| `vektis_zoek` | `/api/search?q=` | `query` | Site search, JSON. Cheap. |

Suggested order: `zorgaanbod_stats` and `tog_tarief` first (they complement the AGB tools directly), then the static files (UZOVI, codelijsten), then open data.

## Not planned

Needs a contract or Vektis account: AGB Raadpleegdienst, UBO, RIZ, IFM, TOGBEST, Zorgprisma dashboards. ISI-register has no public list yet.
