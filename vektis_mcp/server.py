"""The public MCP surface: tool schemas (the contract in docs/tools.md), input
normalization and error translation. Settings, the pacer, the client and the
service are built in the lifespan, never at import time, so importing this
module never touches the network.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ResourceError, ToolError, ValidationError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from pydantic import BeforeValidator, Field
from pydantic import ValidationError as PydanticValidationError

from . import codes
from .agb.client import AgbClient
from .agb.errors import InvalidInput, ParseError, SourceBlocked, SourceUnavailable
from .agb.pacing import Pacer
from .agb.service import AgbService, build_search_criteria
from .agb.shared_pacing import SharedPacer, default_state_path
from .codes import (
    ZORGSOORT_ORGANISATIE_DESC,
    ZORGSOORT_ZORGVERLENER_DESC,
    ZorgsoortOrganisatie,
    ZorgsoortZorgverlener,
)
from .models import (
    CodeLookupResponse,
    OrganisatieSearchResponse,
    RecordResponse,
    RecordSection,
    RecordType,
    SearchResponse,
    Side,
)
from .settings import Settings
from .text import drop_format_chars

logger = logging.getLogger("vektis_mcp.server")

#: Prefix for source-side failures, so a client can tell them apart without parsing prose.
_ERROR_CATEGORY = {
    SourceUnavailable: "source_unavailable",
    SourceBlocked: "source_blocked",
    ParseError: "parse_error",
}


@dataclass(frozen=True)
class AppContext:
    """What one server process shares across every tool call."""

    settings: Settings
    pacer: Pacer
    service: AgbService


#: Test seam: an `httpx` transport and fetch clock the lifespan hands to the client. None in production.
_transport_override: httpx.AsyncBaseTransport | None = None
_now_override: Callable[[], datetime] | None = None
_pacing_file_override: Path | None = None


def configure(
    transport: httpx.AsyncBaseTransport | None,
    *,
    now: Callable[[], datetime] | None = None,
    pacing_file: Path | None = None,
) -> None:
    """Install (or clear) the HTTP transport, fetch clock and pacing file the next lifespan will use.

    With a transport and no pacing file, pacing stays inside the process, so
    tests never touch the user's real pacing file.
    """
    global _transport_override, _now_override, _pacing_file_override
    _transport_override = transport
    _now_override = now
    _pacing_file_override = pacing_file


def _build_pacer(settings: Settings) -> Pacer:
    if _transport_override is not None and _pacing_file_override is None:
        return Pacer.from_settings(settings)
    return SharedPacer(settings.request_interval_seconds, _pacing_file_override or default_state_path())


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[AppContext]:
    """Build settings, the pacer and the service once per server, shared by every session. No I/O."""
    settings = Settings.from_env()
    pacer = _build_pacer(settings)
    service = AgbService(AgbClient(settings, pacer, transport=_transport_override, now=_now_override))
    logger.info(
        "event=startup interval=%.2fs timeout=%.0fs deadline=%.0fs retries=%d",
        settings.request_interval_seconds,
        settings.http_timeout_seconds,
        settings.tool_deadline_seconds,
        settings.max_retries,
    )
    try:
        yield AppContext(settings=settings, pacer=pacer, service=service)
    finally:
        logger.info("event=shutdown")


def _package_version() -> str:
    try:
        return version("vektis-mcp")
    except PackageNotFoundError:  # pragma: no cover - running from an uninstalled tree
        return "0+unknown"


#: Plain wording for schema failures, replacing pydantic's regex and URL.
_ARGUMENT_HINTS = {
    "agbcode": "must be exactly eight digits, leading zeros included, e.g. '01000451'",
    "postcode": "needs four digits, optionally followed by two letters, e.g. '9403' or '9403AA'",
    "kvknummer": "must be 1 to 12 digits, e.g. '12345678'",
    "zorgsoort": "must be a two-digit code, e.g. '01'",
    "query": "must contain an AGB-code or a name",
}
_HINTED_ERROR_TYPES = frozenset({"string_pattern_mismatch", "string_too_short"})


def _plain_validation_message(tool: str, error: PydanticValidationError) -> str:
    """One readable line per invalid argument, without regexes or URLs."""
    problems: list[str] = []
    for item in error.errors(include_url=False):
        loc = ".".join(str(part) for part in item["loc"]) or "arguments"
        hint = _ARGUMENT_HINTS.get(str(item["loc"][0])) if item["loc"] else None
        if hint and item["type"] in _HINTED_ERROR_TYPES:
            got = repr(item.get("input"))
            if len(got) > 40:
                got = got[:39] + "…"
            problems.append(f"{loc} {hint} (got {got})")
        else:
            problems.append(f"{loc}: {item['msg']}")
    return f"Invalid arguments for {tool}: " + "; ".join(problems)


class PlainValidationErrors(Middleware):
    """Rewrite argument-validation failures into plain messages; every other error passes through."""

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext) -> Any:
        try:
            return await call_next(context)
        except ValidationError as exc:
            cause = exc.__cause__
            if isinstance(cause, PydanticValidationError):
                raise ValidationError(_plain_validation_message(context.message.name, cause)) from cause
            raise


def _visible(value: object) -> object:
    """Strip pasted invisible characters before a schema pattern sees the value."""
    return drop_format_chars(value) if isinstance(value, str) else value


#: Patterned strings, checked only after zero-width spaces, BOMs and other
#: invisible format characters are dropped. The pattern sits inside the type,
#: ahead of the validator, so it stays in the published JSON schema.
PostcodeStr = Annotated[str, Field(pattern=r"^[1-9][0-9]{3}\s?([A-Za-z]{2})?$"), BeforeValidator(_visible)]
KvknummerStr = Annotated[str, Field(pattern=r"^[0-9]{1,12}$"), BeforeValidator(_visible)]
AgbcodeStr = Annotated[str, Field(pattern=r"^[0-9]{8}$"), BeforeValidator(_visible)]
ZorgsoortCodeStr = Annotated[str, Field(pattern=r"^[0-9]{2}$"), BeforeValidator(_visible)]


_LIVE_TOOL = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": True}
_OFFLINE_TOOL = {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False}


mcp = FastMCP(
    "vektis",
    instructions=(
        "Search and read the public Vektis AGB-register. "
        "agb_search_zorgverleners finds individual care providers; "
        "agb_search_organisaties finds ondernemingen (legal entities) and vestigingen (locations). "
        "Follow up with agb_get_record for a profile and optional detail sections: "
        "contact (addresses, telefoon, e-mail; organisations only), erkenningen (BIG, KvK-nummer, WTZA) "
        "and relaties (linked zorgverleners, vestigingen, ondernemingen). "
        "When source_truncated is true, narrow with zorgsoort or organisation location filters. "
        "When ended_hidden is above 0, ended records matched too; pass include_ended=true to see them. "
        "Search returns candidates, not confirmed identities. Use agb_lookup_codes to discover filter codes. "
        "A source_blocked error means Vektis is refusing this IP; do not retry right away."
    ),
    version=_package_version(),
    lifespan=lifespan,
    middleware=[PlainValidationErrors()],
    mask_error_details=True,
)


def _service(ctx: Context) -> AgbService:
    app: AppContext = ctx.lifespan_context  # type: ignore[assignment]
    return app.service


@contextmanager
def _translated_errors(error: type[ToolError | ResourceError] = ToolError) -> Iterator[None]:
    """Turn expected failures into errors whose message reaches the client even when details are masked.

    Bad input keeps its message; source failures get a category prefix. Never an
    empty result or a `not_found` record.
    """
    try:
        yield
    except InvalidInput as exc:
        raise error(str(exc)) from exc
    except (SourceUnavailable, SourceBlocked, ParseError) as exc:
        raise error(f"{_ERROR_CATEGORY.get(type(exc), 'source_error')}: {exc}") from exc


@mcp.tool(title="Search zorgverleners", annotations=_LIVE_TOOL)
async def agb_search_zorgverleners(
    ctx: Context,
    query: str = Field(
        min_length=1,
        pattern=r"\S",
        description="AGB-code or name. Digits match as a substring of the code, letters match the name.",
    ),
    zorgsoort: ZorgsoortZorgverlener | None = Field(None, description=ZORGSOORT_ZORGVERLENER_DESC),
    kwalificaties: list[str] | None = Field(
        None,
        description="Four-digit kwalificatie codes to filter on, e.g. ['0101']; several match any of them. See agb_lookup_codes.",
    ),
    include_ended: bool = Field(
        False,
        description="Keep records whose einddatum has passed. When false, ended matches are dropped and counted in ended_hidden; a future einddatum is still active and always kept.",
    ),
    limit: int = Field(25, ge=1, le=500, description="Maximum results to return, 1 to 500. There is no offset."),
) -> SearchResponse:
    """Search the AGB-register for individual zorgverleners (huisartsen, tandartsen, fysiotherapeuten, ...).

    Results carry initials-only names and no address; use agb_get_record for detail sections.
    Ended records are hidden unless include_ended is true; ended_hidden counts them.
    """
    with _translated_errors():
        criteria = build_search_criteria(
            "zorgverlener",
            query=query,
            zorgsoort=zorgsoort,
            kwalificaties=kwalificaties,
            include_ended=include_ended,
        )
        return await _service(ctx).search(criteria, limit)


@mcp.tool(title="Search organisaties", annotations=_LIVE_TOOL)
async def agb_search_organisaties(
    ctx: Context,
    query: str | None = Field(
        None,
        description="AGB-code or name. Digits match as a substring of the code, letters match the name. May be omitted when filtering on plaats, postcode or kvknummer.",
    ),
    zorgsoort: ZorgsoortOrganisatie | None = Field(None, description=ZORGSOORT_ORGANISATIE_DESC),
    kwalificaties: list[str] | None = Field(
        None,
        description="Four-digit kwalificatie codes to filter on, e.g. ['0100']; several match any of them. See agb_lookup_codes.",
    ),
    plaats: str | None = Field(
        None,
        description="City name, matched as a case-insensitive substring: 'Assen' also matches Sassenheim, Wassenaar and Assendelft. Use postcode for a precise area, or check plaats in the results. Vektis rejects apostrophes, hyphens and accents, and stores official names: search 'Hertogenbosch' for 's-Hertogenbosch, 'Leur' for Etten-Leur, 'Gravenhage' for Den Haag.",
    ),
    postcode: PostcodeStr | None = Field(
        None,
        description="Postcode prefix: four digits, optionally followed by two letters, e.g. '9403' or '9403AA'.",
    ),
    kvknummer: KvknummerStr | None = Field(
        None,
        description="KvK-nummer to filter on, 1 to 12 digits, e.g. '12345678'. Substring match.",
    ),
    include_ended: bool = Field(
        False,
        description="Keep records whose einddatum has passed. When false, ended matches are dropped and counted in ended_hidden; a future einddatum is still active and always kept.",
    ),
    limit: int = Field(25, ge=1, le=500, description="Maximum results to return, 1 to 500. There is no offset."),
) -> OrganisatieSearchResponse:
    """Search the AGB-register for ondernemingen (businesses) and vestigingen (locations).

    Require at least one non-empty query, location, KvK, zorgsoort or kwalificatie criterion.
    Results include record_type and an address when available, but no KvK-nummer,
    telefoon or e-mail: read those with agb_get_record (KvK-nummer is in the
    erkenningen section as 'Inschrijving handelsregister'; telefoon and e-mail in contact).
    Ended records are hidden unless include_ended is true; ended_hidden counts them.
    """
    with _translated_errors():
        criteria = build_search_criteria(
            "organisatie",
            query=query,
            zorgsoort=zorgsoort,
            kwalificaties=kwalificaties,
            plaats=plaats,
            postcode=postcode,
            kvknummer=kvknummer,
            include_ended=include_ended,
        )
        return await _service(ctx).search(criteria, limit)


@mcp.tool(title="Get AGB record", annotations=_LIVE_TOOL)
async def agb_get_record(
    ctx: Context,
    agbcode: AgbcodeStr = Field(description="Eight-digit AGB-code, leading zeros included, e.g. '01000451'."),
    record_type: RecordType | None = Field(
        None,
        description="zorgverlener (person), onderneming (business) or vestiging (location). "
        "Pass the type from search. If omitted, return alternatives when ambiguous; never choose the first match.",
    ),
    sections: list[RecordSection] | None = Field(
        None,
        description="Detail sections to include. "
        "basisregistratie: naam, handelsnamen, geboortenaam, geslacht, academische titel. "
        "contact: addresses, telefoon and e-mail; ondernemingen and vestigingen only, "
        "always unavailable for zorgverleners. "
        "kwalificaties: four-digit kwalificatie codes with start and einde. "
        "erkenningen: BIG-registratie (BIG-nummer), 'Inschrijving handelsregister' (the KvK-nummer, in nummer) "
        "and WTZA meldplicht. "
        "relaties: linked zorgverleners, vestigingen and ondernemingen, plus the parent onderneming of a vestiging. "
        "Omitted means basisregistratie and kwalificaties; [] means identity and status only. "
        "All sections come from the same page, so asking for more costs no extra requests.",
    ),
) -> RecordResponse:
    """Retrieve one exact AGB registration, preserving leading zeros.

    Return found, not_found or ambiguous. For ambiguous, return candidates to retry
    with record_type. A found record includes identity, status, source_url and
    retrieved_at. Request sections for more: contact for telefoon, e-mail and
    addresses; erkenningen for the KvK-nummer ('Inschrijving handelsregister') and
    BIG-nummer; relaties for who works where. Source failures are tool errors,
    never not_found responses; a parse_error that names one section can be
    avoided by retrying without that section.
    """
    with _translated_errors():
        return await _service(ctx).get_record(agbcode, record_type, sections)


@mcp.tool(title="Look up filter codes", annotations=_OFFLINE_TOOL)
def agb_lookup_codes(
    entity_kind: Side = Field(description="zorgverlener for people or organisatie for businesses and locations."),
    zorgsoort: ZorgsoortCodeStr | None = Field(None, description="Optional two-digit parent zorgsoort code."),
    query: str | None = Field(
        None,
        description="Optional code or label substring, matched case-insensitively. Return all matches; never guess an ambiguous label.",
    ),
) -> CodeLookupResponse:
    """Discover zorgsoort and kwalificatie filter codes and labels.

    Without filters, list zorgsoorten. With zorgsoort, list its kwalificaties.
    With query alone, search both levels. With both, search kwalificaties under
    that zorgsoort. Each kwalificatie includes its parent_code. Unknown parents
    are input errors; an unmatched query returns an empty results list.
    """
    with _translated_errors():
        return codes.lookup_codes(entity_kind, zorgsoort, query)


@mcp.resource("vektis://codes/{side}", title="Zorgsoort and kwalificatie codes", mime_type="application/json")
def codes_resource(side: str) -> str:
    """Zorgsoorten and their kwalificaties for one side of the register, as JSON."""
    with _translated_errors(ResourceError):
        return json.dumps(codes.side_codes(side), ensure_ascii=False)  # type: ignore[arg-type]


__all__ = ["AppContext", "configure", "lifespan", "mcp"]
