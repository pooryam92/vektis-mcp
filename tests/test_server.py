"""The real FastMCP server, exercised through real MCP sessions.

These tests start `vektis_mcp.server.mcp` itself — lifespan, tool schemas, error
translation and all — and talk to it through FastMCP's in-memory client. The
only fake is the `httpx` transport the lifespan picks up from
`server.configure()`, so the source client, pacer and parsers are the
production ones. The stdio and HTTP transports are covered in
`test_transports.py`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.client import CallToolResult

from vektis_mcp import server
from vektis_mcp.agb.constants import FORM_URL, RESULTS_URL
from vektis_mcp.agb.parsers import encode_vestiging_slug
from vektis_mcp.models import OrganisatieSearchResponse, RecordResponse, SearchResponse

FIXTURES = Path(__file__).parent / "fixtures" / "agb"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


FORM_HTML = fixture("search_form.html")
RESULTS_ZORGVERLENER = fixture("search_results_zorgverlener.html")
RECORD_ZORGVERLENER = fixture("record_zorgverlener.html")
RECORD_ONDERNEMING = fixture("record_onderneming.html")
RECORD_NOT_FOUND = fixture("record_not_found.html")

ZV_CODE = "01999001"
RECORD_BASE = "https://www.vektis.nl/agb-register/"

#: The public input schemas. Hardcoded on purpose: these property names are the
#: contract an MCP client sees, so a refactor must not quietly rename one.
EXPECTED_PROPERTIES = {
    "agb_search_zorgverleners": ["include_ended", "kwalificaties", "limit", "query", "zorgsoort"],
    "agb_search_organisaties": [
        "include_ended",
        "kvknummer",
        "kwalificaties",
        "limit",
        "plaats",
        "postcode",
        "query",
        "zorgsoort",
    ],
    "agb_get_record": ["agbcode", "record_type", "sections"],
    "agb_lookup_codes": ["entity_kind", "query", "zorgsoort"],
}


@pytest.fixture(autouse=True)
def fast_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the inter-request pacing: the mock transport needs no politeness."""
    monkeypatch.setenv("VEKTIS_REQUEST_INTERVAL_SECONDS", "0")


def searching(results_html: str):
    """The verified live search flow, over the mock transport."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url == FORM_URL:
            return httpx.Response(200, html=FORM_HTML)
        if request.method == "POST" and url == RESULTS_URL:
            return httpx.Response(302, headers={"location": f"{RESULTS_URL}#resultaten"})
        if request.method == "GET" and url == RESULTS_URL:
            return httpx.Response(200, html=results_html)
        raise AssertionError(f"unexpected request {request.method} {url}")

    return handler


def records(pages: dict[str, tuple[int, str]]):
    """Serve detail pages by URL; anything unlisted is the rendered 404."""

    def handler(request: httpx.Request) -> httpx.Response:
        status, html = pages.get(str(request.url), (404, RECORD_NOT_FOUND))
        return httpx.Response(status, html=html)

    return handler


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"the tool must not reach the network ({request.url})")


@asynccontextmanager
async def connected(handler=no_network) -> AsyncIterator[Client]:
    """An initialized MCP session against the real server over in-memory streams.

    `server.configure` is the documented test seam: it parks an `httpx` transport
    that the next lifespan hands to its `AgbClient`.
    """
    server.configure(httpx.MockTransport(handler))
    try:
        async with Client(server.mcp) as client:
            yield client
    finally:
        server.configure(None)


async def call(client: Client, tool: str, arguments: dict) -> CallToolResult:
    return await client.call_tool(tool, arguments, raise_on_error=False)


def text_of(result: CallToolResult) -> str:
    return "\n".join(block.text for block in result.content if block.type == "text")


# --- discovery ---------------------------------------------------------------


async def test_list_tools_keeps_the_published_schemas() -> None:
    async with connected() as client:
        tools = await client.list_tools()

    assert [tool.name for tool in tools] == list(EXPECTED_PROPERTIES)
    for tool in tools:
        assert sorted(tool.input_schema["properties"]) == EXPECTED_PROPERTIES[tool.name], tool.name
        # The injected Context parameter must never leak into the schema.
        assert "ctx" not in tool.input_schema["properties"]
    required = {tool.name: tool.input_schema.get("required") for tool in tools}
    assert required == {
        "agb_search_zorgverleners": ["query"],
        "agb_search_organisaties": None,
        "agb_get_record": ["agbcode"],
        "agb_lookup_codes": ["entity_kind"],
    }


async def test_tools_have_human_titles() -> None:
    async with connected() as client:
        tools = await client.list_tools()

    assert {tool.name: tool.title for tool in tools} == {
        "agb_search_zorgverleners": "Search zorgverleners",
        "agb_search_organisaties": "Search organisaties",
        "agb_get_record": "Get AGB record",
        "agb_lookup_codes": "Look up filter codes",
    }


async def test_tools_carry_read_only_annotations() -> None:
    async with connected() as client:
        tools = await client.list_tools()

    hints = {
        tool.name: (
            tool.annotations.read_only_hint,
            tool.annotations.idempotent_hint,
            tool.annotations.open_world_hint,
        )
        for tool in tools
        if tool.annotations is not None
    }
    assert hints == {
        "agb_search_zorgverleners": (True, True, True),
        "agb_search_organisaties": (True, True, True),
        "agb_get_record": (True, True, True),
        "agb_lookup_codes": (True, True, False),
    }


async def test_server_info_reports_the_package_version() -> None:
    async with connected() as client:
        info = client.server_info

    assert info.name == "vektis"
    assert info.version == version("vektis-mcp")


async def test_sections_description_says_where_the_kvk_nummer_lives() -> None:
    async with connected() as client:
        tools = await client.list_tools()

    tools = {tool.name: tool for tool in tools}
    sections = tools["agb_get_record"].input_schema["properties"]["sections"]["description"]
    for needle in ("telefoon", "e-mail", "KvK-nummer", "Inschrijving handelsregister", "BIG", "WTZA", "zorgverleners"):
        assert needle in sections, needle
    assert "erkenningen" in (tools["agb_search_organisaties"].description or "")
    plaats = tools["agb_search_organisaties"].input_schema["properties"]["plaats"]["description"]
    assert "substring" in plaats and "postcode" in plaats


@pytest.mark.parametrize(
    "tool, arguments, expected",
    [
        ("agb_search_organisaties", {"postcode": "94"}, "postcode needs four digits"),
        ("agb_search_organisaties", {"kvknummer": "KvK123"}, "kvknummer must be 1 to 12 digits"),
        ("agb_get_record", {"agbcode": "1000451"}, "agbcode must be exactly eight digits"),
        ("agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "1"}, "zorgsoort must be a two-digit code"),
        ("agb_search_zorgverleners", {"query": " "}, "query must contain an AGB-code or a name"),
    ],
)
async def test_argument_errors_read_plainly(tool: str, arguments: dict, expected: str) -> None:
    async with connected() as client:  # no request may be made for bad input
        result = await call(client, tool, arguments)

    assert result.is_error is True
    message = text_of(result)
    assert expected in message
    assert "pydantic.dev" not in message
    assert "should match pattern" not in message


async def test_other_argument_errors_drop_the_pydantic_url() -> None:
    async with connected() as client:
        result = await call(client, "agb_search_zorgverleners", {"query": "01999", "limit": 0})

    assert result.is_error is True
    message = text_of(result)
    assert "limit: Input should be greater than or equal to 1" in message
    assert "pydantic.dev" not in message


async def test_unknown_arguments_are_rejected_plainly() -> None:
    """A misspelled argument is an error, not silently dropped."""
    async with connected() as client:  # no request may be made for bad input
        result = await call(client, "agb_get_record", {"agbcode": ZV_CODE, "record_typ": "zorgverlener"})

    assert result.is_error is True
    assert text_of(result) == "Invalid arguments for agb_get_record: record_typ: Unexpected keyword argument"


# --- search ------------------------------------------------------------------


async def test_search_zorgverleners_returns_structured_content() -> None:
    async with connected(searching(RESULTS_ZORGVERLENER)) as client:
        result = await call(client, "agb_search_zorgverleners", {"query": "01999", "limit": 3})

    assert result.is_error is False
    assert result.structured_content is not None
    response = SearchResponse.model_validate(result.structured_content)
    assert [r.agbcode for r in response.results] == ["01999001", "01999002"]
    assert (response.returned_count, response.source_total) == (2, 4)
    assert (response.has_more, response.source_truncated) == (False, False)
    assert response.applied_filters.query == "01999"
    assert response.applied_filters.kwalificaties is None
    assert response.ended_hidden == 2
    # People search takes no location filters, so it does not echo them.
    assert set(result.structured_content["applied_filters"]) == {
        "query",
        "zorgsoort",
        "kwalificaties",
        "include_ended",
    }


async def test_search_organisaties_accepts_location_filters() -> None:
    html = fixture("search_results_organisatie.html")
    async with connected(searching(html)) as client:
        result = await call(client, "agb_search_organisaties", {"plaats": " Teststad ", "postcode": "1234 ab"})

    response = OrganisatieSearchResponse.model_validate(result.structured_content)
    assert [r.record_type for r in response.results] == ["onderneming", "vestiging"]
    assert response.applied_filters.postcode == "1234AB"
    assert response.applied_filters.plaats == "Teststad"


async def test_pasted_invisible_characters_pass_the_schema_patterns() -> None:
    """A zero-width space or BOM copied along with a code is dropped before the pattern check."""
    html = fixture("search_results_organisatie.html")
    async with connected(searching(html)) as client:
        search = await call(
            client, "agb_search_organisaties", {"postcode": "\ufeff1234\u200bAB", "kvknummer": "1234\u200b5678"}
        )
        lookup = await call(client, "agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "0\u200b1"})
    pages = {f"{RECORD_BASE}zorgverlener-{ZV_CODE}": (200, RECORD_ZORGVERLENER)}
    async with connected(records(pages)) as client:
        record = await call(
            client, "agb_get_record", {"agbcode": f"{ZV_CODE[:4]}\u200b{ZV_CODE[4:]}", "record_type": "zorgverlener"}
        )

    assert search.is_error is False, text_of(search)
    filters = OrganisatieSearchResponse.model_validate(search.structured_content).applied_filters
    assert (filters.postcode, filters.kvknummer) == ("1234AB", "12345678")
    assert lookup.is_error is False, text_of(lookup)
    assert record.is_error is False, text_of(record)
    assert record.structured_content["record"]["agbcode"] == ZV_CODE


async def test_search_organisaties_without_a_criterion_is_a_tool_error() -> None:
    async with connected() as client:
        result = await call(client, "agb_search_organisaties", {})

    assert result.is_error is True
    assert "at least one criterion" in text_of(result)
    assert result.structured_content is None


async def test_unknown_kwalificatie_is_a_tool_error() -> None:
    async with connected() as client:
        result = await call(client, "agb_search_zorgverleners", {"query": "01999", "kwalificaties": ["9999"]})

    assert result.is_error is True
    assert "Unknown kwalificatie codes" in text_of(result)


async def test_source_failure_is_a_tool_error_not_an_empty_result() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with connected(failing) as client:
        result = await call(client, "agb_search_zorgverleners", {"query": "01999"})

    assert result.is_error is True
    message = text_of(result)
    assert "source_unavailable" in message
    assert result.structured_content is None


async def test_vektis_block_page_is_source_blocked_not_a_parse_error() -> None:
    """Vektis serves 'foutcode 606' with HTTP 200 to a blocked IP."""
    blocked = fixture("blocked_606.html")
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, html=blocked)

    async with connected(handler) as client:
        search = await call(client, "agb_search_zorgverleners", {"query": "01999"})
        record = await call(client, "agb_get_record", {"agbcode": ZV_CODE})

    for result in (search, record):
        assert result.is_error is True
        assert "source_blocked: " in text_of(result)
        assert "parse_error" not in text_of(result)
    # A block is never retried, and get_record stops probing.
    assert len(requests) == 2


async def test_source_side_validation_reaches_the_client_as_an_input_error() -> None:
    """Live 2026-12-19: Vektis bounces a plaats with an apostrophe back to the form."""
    form_gets = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal form_gets
        if request.method == "GET" and str(request.url) == FORM_URL:
            form_gets += 1
            return httpx.Response(200, html=FORM_HTML if form_gets == 1 else fixture("search_form_invalid.html"))
        if request.method == "POST":
            return httpx.Response(302, headers={"location": FORM_URL})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    async with connected(handler) as client:
        result = await call(client, "agb_search_organisaties", {"plaats": "'s-Hertogenbosch"})

    assert result.is_error is True
    assert text_of(result).startswith("Vektis rejected plaats: 'Het veld plaats bevat een ongeldig formaat.'")
    assert form_gets == 2


async def test_unparseable_page_is_a_tool_error() -> None:
    async with connected(searching("<html><body>Onderhoud</body></html>")) as client:
        result = await call(client, "agb_search_zorgverleners", {"query": "01999"})

    assert result.is_error is True
    assert "parse_error" in text_of(result)


# --- get_record --------------------------------------------------------------


async def test_get_record_found() -> None:
    pages = {f"{RECORD_BASE}zorgverlener-{ZV_CODE}": (200, RECORD_ZORGVERLENER)}
    async with connected(records(pages)) as client:
        result = await call(client, "agb_get_record", {"agbcode": ZV_CODE, "record_type": "zorgverlener"})

    response = RecordResponse.model_validate(result.structured_content)
    assert response.outcome == "found"
    assert response.record is not None
    assert (response.record.agbcode, response.record.naam) == (ZV_CODE, "A. Testpersoon")
    assert response.record.requested_sections == ["basisregistratie", "kwalificaties"]
    assert response.candidates == []


async def test_get_record_not_found() -> None:
    async with connected(records({})) as client:
        result = await call(client, "agb_get_record", {"agbcode": "01999999"})

    response = RecordResponse.model_validate(result.structured_content)
    assert result.is_error is False
    assert response.outcome == "not_found"
    assert response.record is None
    assert response.candidates == []


async def test_get_record_ambiguous_across_types() -> None:
    pages = {
        f"{RECORD_BASE}zorgverlener-{ZV_CODE}": (200, RECORD_ZORGVERLENER),
        f"{RECORD_BASE}onderneming-{ZV_CODE}": (200, RECORD_ONDERNEMING.replace("01999100", ZV_CODE)),
    }
    async with connected(records(pages)) as client:
        result = await call(client, "agb_get_record", {"agbcode": ZV_CODE})

    response = RecordResponse.model_validate(result.structured_content)
    assert response.outcome == "ambiguous"
    assert response.record is None
    assert [c.record_type for c in response.candidates] == ["zorgverlener", "onderneming"]


async def test_get_record_sections_can_be_emptied() -> None:
    pages = {f"{RECORD_BASE}zorgverlener-{ZV_CODE}": (200, RECORD_ZORGVERLENER)}
    async with connected(records(pages)) as client:
        result = await call(
            client,
            "agb_get_record",
            {"agbcode": ZV_CODE, "record_type": "zorgverlener", "sections": []},
        )

    response = RecordResponse.model_validate(result.structured_content)
    assert response.record is not None
    assert response.record.requested_sections == []
    assert response.record.basisregistratie is None


async def test_get_record_reports_unavailable_sections() -> None:
    pages = {f"{RECORD_BASE}zorgverlener-{ZV_CODE}": (200, RECORD_ZORGVERLENER)}
    async with connected(records(pages)) as client:
        result = await call(
            client,
            "agb_get_record",
            {"agbcode": ZV_CODE, "record_type": "zorgverlener", "sections": ["contact", "relaties"]},
        )

    response = RecordResponse.model_validate(result.structured_content)
    assert response.record is not None
    assert response.record.unavailable_sections == ["contact"]
    assert response.record.relaties is not None


async def test_get_record_onderneming_without_zorgverleners() -> None:
    code = "01999100"
    pages = {f"{RECORD_BASE}onderneming-{code}": (200, fixture("record_onderneming_empty_relation.html"))}
    async with connected(records(pages)) as client:
        result = await call(
            client,
            "agb_get_record",
            {"agbcode": code, "record_type": "onderneming", "sections": ["relaties"]},
        )

    assert result.is_error is False
    response = RecordResponse.model_validate(result.structured_content)
    assert response.record is not None and response.record.relaties is not None
    assert response.record.relaties.zorgverleners == []
    assert response.record.relaties.vestigingen[0].adres == "Teststraat 1, 1234AB Teststad"


async def test_get_record_probe_failure_is_a_tool_error() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with connected(failing) as client:
        result = await call(client, "agb_get_record", {"agbcode": ZV_CODE})

    assert result.is_error is True
    assert "source_unavailable" in text_of(result)
    assert "not_found" not in text_of(result)


async def test_get_record_vestiging_resolves_from_the_slug_url() -> None:
    code = "71999001"
    pages = {f"{RECORD_BASE}vestiging-{encode_vestiging_slug(code)}": (200, fixture("record_vestiging.html"))}
    async with connected(records(pages)) as client:
        result = await call(client, "agb_get_record", {"agbcode": code, "record_type": "vestiging"})

    response = RecordResponse.model_validate(result.structured_content)
    assert response.outcome == "found"
    assert response.record is not None
    assert response.record.agbcode == code


# --- lookup and resource -----------------------------------------------------


async def test_lookup_codes_needs_no_network() -> None:
    async with connected() as client:  # any request would fail the test
        listing = await call(client, "agb_lookup_codes", {"entity_kind": "zorgverlener"})
        narrowed = await call(client, "agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "01"})
        searched = await call(client, "agb_lookup_codes", {"entity_kind": "organisatie", "query": "huisarts"})

    assert listing.is_error is False
    kinds = {match["kind"] for match in listing.structured_content["results"]}
    assert kinds == {"zorgsoort"}
    assert {match["code"] for match in narrowed.structured_content["results"]} == {
        "0101",
        "0102",
        "0103",
        "0110",
    }
    assert all(
        "huisarts" in match["naam"].casefold() or "huisarts" in match["code"]
        for match in searched.structured_content["results"]
    )


async def test_lookup_codes_unknown_zorgsoort_is_a_tool_error() -> None:
    async with connected() as client:
        result = await call(client, "agb_lookup_codes", {"entity_kind": "zorgverlener", "zorgsoort": "99"})

    assert result.is_error is True
    assert "Unknown zorgsoort" in text_of(result)


async def test_codes_resource_reads() -> None:
    async with connected() as client:
        templates = await client.list_resource_templates()
        contents = await client.read_resource("vektis://codes/zorgverlener")

    assert [(t.uri_template, t.title, t.mime_type) for t in templates] == [
        ("vektis://codes/{side}", "Zorgsoort and kwalificatie codes", "application/json")
    ]
    assert len(contents) == 1
    assert contents[0].mime_type == "application/json"
    table = json.loads(contents[0].text)  # type: ignore[union-attr]
    assert table["01"]["naam"] == "Huisartsen"
    assert table["01"]["kwalificaties"]["0101"] == "Huisarts"


async def test_codes_resource_rejects_an_unknown_side() -> None:
    async with connected() as client:
        with pytest.raises(Exception, match="Unknown entity_kind"):
            await client.read_resource("vektis://codes/ziekenhuis")


# --- error masking -----------------------------------------------------------


async def test_unexpected_exceptions_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only reviewed messages reach the client; a bug's details stay on the server."""

    def broken(*args: object) -> None:
        raise RuntimeError("internal detail 7f3a")

    monkeypatch.setattr(server.codes, "lookup_codes", broken)
    async with connected() as client:
        result = await call(client, "agb_lookup_codes", {"entity_kind": "zorgverlener"})

    assert result.is_error is True
    assert "7f3a" not in text_of(result)
    assert "agb_lookup_codes" in text_of(result)


async def test_unexpected_resource_exceptions_are_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("internal detail 7f3a")

    monkeypatch.setattr(server.codes, "side_codes", broken)
    async with connected() as client:
        with pytest.raises(Exception) as caught:
            await client.read_resource("vektis://codes/zorgverlener")

    assert "7f3a" not in str(caught.value)


async def test_expected_errors_survive_masking() -> None:
    blocked = fixture("blocked_606.html")
    async with connected(lambda request: httpx.Response(200, html=blocked)) as client:
        bad_code = await call(client, "agb_get_record", {"agbcode": "123"})
        unknown = await call(client, "agb_search_zorgverleners", {"query": "01999", "kwalificaties": ["9999"]})
        source = await call(client, "agb_get_record", {"agbcode": ZV_CODE, "record_type": "zorgverlener"})

    assert text_of(bad_code).startswith("Invalid arguments for agb_get_record: agbcode must be exactly eight digits")
    assert text_of(unknown) == "Unknown kwalificatie codes for zorgverlener: 9999."
    assert text_of(source).startswith("source_blocked: ")
