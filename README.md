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

| App | Zo voeg je het toe | Handleiding |
| --- | --- | --- |
| Claude | Zet de configuratie hieronder in `claude_desktop_config.json` en start de app opnieuw | [Claude](https://qontex.nl/handleidingen/claude/server-op-je-computer) |
| Claude Code | `claude mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp` | [Claude Code](https://qontex.nl/handleidingen/claude/claude-code) |
| ChatGPT | Voeg in de desktop-app een MCP-server van het type STDIO toe, met `uvx` als startcommando en als argumenten `--from`, `git+https://github.com/pooryam92/vektis-mcp` en `vektis-mcp`. De server werkt daarna in Codex. | [ChatGPT](https://qontex.nl/handleidingen/chatgpt/server-op-je-computer) |
| Codex | `codex mcp add vektis -- uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp` | [Codex](https://qontex.nl/handleidingen/chatgpt/codex) |

Configuratie voor Claude:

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

ChatGPT op het web werkt alleen met servers op afstand: draai de server dan over
HTTP achter een openbare HTTPS-URL.

**Over HTTP**, op `http://127.0.0.1:8000/mcp`:

```sh
uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp --transport streamable-http
```

Lees eerst [de uitleg over HTTP](docs/architecture.md#http) (Engels) als je de
server openbaar wilt maken.

## Voorbeeldvragen

- "Zoek huisartsenpraktijken in Assen."
- "Wat is AGB-code 01000451 en is die nog actief?"
- "Zoek tandartspraktijken met postcode 9403 en geef hun KvK-nummer."

## Hoe het werkt

Er is geen officiële API, dus de server leest dezelfde openbare pagina's als een
browser. Al jouw servers op één computer delen één tempo, standaard één verzoek per
seconde.

## Instellingen

Alles is optioneel, via omgevingsvariabelen (het `env`-blok van je client).

| Variabele | Standaard | Betekenis |
| --- | --- | --- |
| `VEKTIS_REQUEST_INTERVAL_SECONDS` | `1.0` | Minimale tijd tussen verzoeken aan vektis.nl, gedeeld door al jouw servers op één computer |
| `VEKTIS_HTTP_TIMEOUT_SECONDS` | `20` | Maximale duur van één verzoek |
| `VEKTIS_TOOL_DEADLINE_SECONDS` | `60` | Maximale duur per zoekopdracht of opgevraagde pagina, inclusief wachten; minstens de timeout plus twee keer het interval |
| `VEKTIS_MAX_RETRIES` | `2` | Nieuwe pogingen na de eerste |
| `VEKTIS_USER_AGENT` | die van Chrome | User-Agent die Vektis ziet; alleen afdrukbare ASCII-tekens |

Opties op de opdrachtregel zie je met
`uvx --from git+https://github.com/pooryam92/vektis-mcp vektis-mcp --help`.

## Beperkingen

- Een zoekopdracht toont maximaal 500 rijen. Staat `source_truncated` op
  `true`, zoek dan gerichter.
- `plaats` zoekt op een deel van de officiële plaatsnaam. Gebruik geen apostrof,
  koppelteken of accenten: "Hertogenbosch", "Leur" voor Etten-Leur, "Gravenhage"
  voor Den Haag. "Assen" vindt ook Wassenaar, dus controleer het adres.
- In zoekresultaten zie je beëindigde registraties alleen met `include_ended`.
- Vektis blokkeert een IP-adres dat te veel verzoeken stuurt. Je krijgt dan een
  `source_blocked`-fout en de server stuurt 30 minuten niets.
- Het register bevat namen en contactgegevens van zorgprofessionals. Houd je aan de
  voorwaarden van Vektis en de privacywetgeving.

## Ontwikkelen

```sh
git clone https://github.com/pooryam92/vektis-mcp
cd vektis-mcp
uv sync
uv run vektis-mcp                   # de server zelf
uv run python -m tests.mock_vektis  # met testgegevens in plaats van Vektis
uv run pytest -q                    # volledig offline
```

Meer in het Engels: [architectuur en tests](docs/architecture.md),
[gedrag van de Vektis-site](docs/agb-source-notes.md) en [plannen](ROADMAP.md).

## Licentie

MIT voor de code, zie [LICENSE](LICENSE). De gegevens uit het register zijn van
Vektis en vallen onder de voorwaarden op vektis.nl.
