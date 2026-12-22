# Vektis MCP

<!-- mcp-name: io.github.pooryam92/vektis-mcp -->

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/protocol-MCP-black)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Met [Vektis MCP](https://qontex.nl/uitbreiding/vektis-mcp) zoek je vanuit Claude,
ChatGPT of een andere MCP-client in het openbare
[AGB-register](https://www.vektis.nl/agb-register) van Vektis: zorgverleners,
ondernemingen, vestigingen en hun registraties. Zonder API-sleutel en zonder
account.

> Onofficieel. Dit project is niet verbonden aan of goedgekeurd door Vektis. Elke
> aanroep leest het openbare register live; er worden geen gegevens uit het
> register bewaard.

## Wat je krijgt

| Tool of resource | Wat het doet |
| --- | --- |
| `agb_search_zorgverleners` | Zoekt personen op AGB-code of naam, met filters op zorgsoort en kwalificaties |
| `agb_search_organisaties` | Zoekt ondernemingen en vestigingen op code, naam, plaats, postcode, KvK-nummer, zorgsoort of kwalificaties |
| `agb_get_record` | Leest één registratie, met naar keuze basisregistratie, contact, kwalificaties, erkenningen en relaties |
| `agb_lookup_codes` | Zoekt codes voor zorgsoorten en kwalificaties op, offline |
| `vektis://codes/{side}` | De volledige codetabel voor `zorgverlener` of `organisatie`, als JSON |

Parameters, velden en foutmeldingen staan in [docs/tools.md](docs/tools.md) (Engels).

## Installatie

Je hebt [uv](https://docs.astral.sh/uv/), [git](https://git-scm.com/) en internet
nodig. Het pakket staat nog niet op PyPI, dus `uvx` installeert het rechtstreeks
vanaf GitHub. De eerste start duurt ongeveer 20 seconden.

**Claude** ([zo voeg je het toe](https://qontex.nl/handleidingen/claude/server-op-je-computer)):
zet dit in de desktop-app in `claude_desktop_config.json` en start de app opnieuw.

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

**Claude Code** ([zo voeg je het toe](https://qontex.nl/handleidingen/claude/claude-code)):

```sh
claude mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp
```

**ChatGPT** ([zo voeg je het toe](https://qontex.nl/handleidingen/chatgpt/server-op-je-computer)):
voeg in de desktop-app een MCP-server van het type STDIO toe. Die werkt daarna in
Codex, in de app en in de terminal.

- Startcommando: `uvx`
- Argumenten, elk op een eigen regel: `--from`, `git+https://github.com/pooryam92/vektis-mcp`, `vektis-mcp`

**Codex** ([zo voeg je het toe](https://qontex.nl/handleidingen/chatgpt/codex)):

```sh
codex mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp
```

ChatGPT op het web werkt alleen met servers op afstand: draai de server dan over
HTTP (zie hieronder) achter een openbare HTTPS-URL.

### Vanuit een lokale kopie

```sh
git clone https://github.com/pooryam92/vektis-mcp
cd vektis-mcp
uv sync
uv run vektis-mcp
```

Gebruik in de configuratie van je client `"command": "uv"` met
`"args": ["--directory", "/absoluut/pad/naar/vektis-mcp", "run", "vektis-mcp"]`.

### Over HTTP

De server gebruikt dan Streamable HTTP op `/mcp`:

```sh
uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp --transport streamable-http --host 127.0.0.1 --port 8000
claude mcp add --transport http vektis http://127.0.0.1:8000/mcp
```

Op een loopback-adres weigert de server een vreemde `Host`-header met 421 en een
vreemde `Origin` met 403. Op een ander adres, zoals `0.0.0.0`, accepteert hij elke
`Host`. Achter een tunnel of reverse proxy sta je de openbare hostnaam toe met
`FASTMCP_HTTP_ALLOWED_HOSTS='["mcp.example.com"]'`. Clients in de browser hebben ook
hun origin nodig, zelfs die van de server zelf:
`FASTMCP_HTTP_ALLOWED_ORIGINS='["https://app.example.com"]'`. Zet HTTPS,
authenticatie en een limiet op het aantal verzoeken voor de server voordat je hem
openbaar maakt.

## Voorbeeldvragen

- "Zoek huisartsenpraktijken in Assen."
- "Wat is AGB-code 01000451 en is die nog actief?"
- "Welke zorgverleners werken bij vestiging 71001001?"
- "Geef de contactgegevens en erkenningen van onderneming 01010001."
- "Zoek tandartspraktijken met postcode 9403 en geef hun KvK-nummer."
- "Welke kwalificatiecodes zijn er voor zorgsoort 01?"

## Hoe het werkt

```mermaid
flowchart LR
    Client[MCP-client] -->|stdio of HTTP| Server[vektis-mcp]
    Server -->|HTTPS, gespreid| Vektis[vektis.nl/agb-register]
    Vektis -->|openbare pagina's| Parsers[HTML-parsers]
    Parsers -->|JSON-resultaten| Client
```

Er is geen officiële API, dus de server leest dezelfde openbare pagina's als een
browser. Alle servers op één computer delen één tempo, standaard één verzoek per
seconde. Een pagina die de server niet herkent geeft een fout, nooit een leeg
resultaat.

## Instellingen

Alles is optioneel en stel je in als omgevingsvariabele (het `env`-blok van je
client).

| Variabele | Standaard | Betekenis |
| --- | --- | --- |
| `VEKTIS_REQUEST_INTERVAL_SECONDS` | `1.0` | Minimale tijd tussen verzoeken aan vektis.nl, gedeeld door alle servers op één computer |
| `VEKTIS_HTTP_TIMEOUT_SECONDS` | `20` | Maximale duur van één verzoek |
| `VEKTIS_TOOL_DEADLINE_SECONDS` | `60` | Maximale duur van een zoekopdracht of van één opgevraagde pagina, inclusief wachten en nieuwe pogingen; minstens de timeout plus twee keer het interval |
| `VEKTIS_MAX_RETRIES` | `2` | Nieuwe pogingen na de eerste |
| `VEKTIS_USER_AGENT` | die van Chrome | User-Agent die Vektis ziet; alleen afdrukbare ASCII-tekens |

Bij een ongeldige waarde stopt de server meteen, met één regel uitleg op stderr.

Opties op de opdrachtregel: `--transport stdio|streamable-http` (standaard
`stdio`), `--host`, `--port` en `--log-level` (standaard `INFO`). Logs gaan naar
stderr en bevatten nooit je zoekopdrachten.

## Begrippen

| Begrip | Betekenis |
| --- | --- |
| AGB-code | Code van acht cijfers, inclusief voorloopnullen. Personen en bedrijven kunnen allebei met `01` beginnen, dus een code is niet altijd uniek. |
| Zorgverlener | Een persoon, zoals een huisarts, tandarts of fysiotherapeut. Zoekresultaten tonen alleen initialen en geen adres. |
| Onderneming | De juridische entiteit: een praktijk, ziekenhuis of bedrijf. |
| Vestiging | Een locatie van een onderneming. |
| Zorgsoort | Code van twee cijfers, zoals `01` voor huisartsen. |
| Kwalificatie | Code van vier cijfers onder een zorgsoort. De tabellen verschillen: `0101` is een huisarts als persoon, `0100` een huisartsenpraktijk. |
| Erkenning | Bijvoorbeeld een BIG- of KvK-inschrijving of een WTZA-melding. |

## Beperkingen

- Zoekresultaten zijn kandidaten, geen bevestigde identiteiten. Lees één registratie
  na met `agb_get_record`.
- Het register toont maximaal 500 rijen per zoekopdracht, zonder vervolgpagina's.
  Is `source_truncated` waar, zoek dan gerichter.
- `plaats` en `kvknummer` zoeken op een deel van de tekst: "Assen" vindt ook
  Sassenheim en Wassenaar. `postcode` zoekt op het begin. Controleer het adres, want
  dat kan buiten je filter vallen.
- `plaats` accepteert geen apostrof, koppelteken of accenten en gebruikt officiële
  namen. Zoek op een deel: "Hertogenbosch", "Leur" voor Etten-Leur, "Gravenhage"
  voor Den Haag.
- Beëindigde registraties zie je alleen met `include_ended`; `ended_hidden` telt de
  weggelaten rijen. De `einddatum` is de laatste geldige dag.
- Een zoekopdracht kost minstens drie verzoeken. Een registratie kost er één, of
  maximaal vier zonder `record_type`, nieuwe pogingen niet meegeteld.
- Vektis blokkeert een IP-adres dat te veel verzoeken stuurt. Je krijgt dan een
  `source_blocked`-fout, en alle servers op je computer sturen 30 minuten niets.
  Andere computers en containers op hetzelfde IP-adres tellen niet mee. De gedeelde
  tijden staan in `vektis-mcp/pacing.json` in je cachemap.
- Het register bevat namen en contactgegevens van zorgprofessionals. Houd je aan de
  voorwaarden van Vektis en de privacywetgeving.
- Alleen het AGB-register wordt ondersteund. Andere bronnen van Vektis staan in de
  [ROADMAP](ROADMAP.md).

## Ontwikkelen

```sh
uv sync
uv run pytest -q                  # volledig offline, met verzonnen gegevens
uv run ruff check && uv run ruff format
```

Draai de echte server met testgegevens in plaats van Vektis (alleen vanuit een
lokale kopie):

```sh
uv run python -m tests.mock_vektis
uv run python -m tests.mock_vektis --transport streamable-http --port 8000
npx @modelcontextprotocol/inspector uv run python -m tests.mock_vektis
```

`tests/snapshots` bevat de uitvoer van elke tool, resource en fout. Werk ze na een
bedoelde wijziging bij met
`VEKTIS_UPDATE_SNAPSHOTS=1 uv run pytest tests/test_snapshots.py` en controleer het
verschil.

Hoe de server is gebouwd staat in [docs/architecture.md](docs/architecture.md), en
hoe de site van Vektis zich gedraagt in
[docs/agb-source-notes.md](docs/agb-source-notes.md) (beide Engels).

## Licentie

MIT voor de code, zie [LICENSE](LICENSE). De gegevens uit het register zijn van
Vektis en vallen onder de voorwaarden op vektis.nl.
