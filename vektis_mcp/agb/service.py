"""Validation, orchestration and response assembly (contract: docs/tools.md).

Only a recognized absence (404 or the rendered not-found page) proves a record does not
exist; client errors propagate, so an outage never reads as ``not_found``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from .. import codes
from ..models import (
    AppliedFilters,
    OrganisatieFilters,
    OrganisatieSearchResponse,
    Record,
    RecordResponse,
    RecordSection,
    RecordType,
    SearchResponse,
    SearchResult,
    Side,
)
from ..text import drop_format_chars
from .client import AgbClient
from .constants import BASE_URL, RENDER_CAP
from .errors import InvalidInput, ParseError
from .parsers import (
    DEFAULT_SECTIONS,
    classify_record_page,
    encode_vestiging_slug,
    has_ended,
    parse_record,
    parse_record_identity,
    parse_search,
    source_date,
)
from .slugs import RECORD_TYPES
from .types import ParsedSearchPage, RecordIdentity, SearchCriteria, SourcePage

__all__ = ["AgbService", "build_search_criteria", "record_url"]

logger = logging.getLogger("vektis_mcp.agb.service")

RECORD_URL_PREFIX = f"{BASE_URL}/agb-register/"

#: Organisation tab only; a browser never sends them for zorgverleners.
_ORGANISATIE_ONLY = ("plaats", "postcode", "kvknummer")


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    return drop_format_chars(value).strip() or None


def _clean_postcode(value: str | None) -> str | None:
    trimmed = _clean(value)
    if trimmed is None:
        return None
    return "".join(trimmed.split()).upper() or None


def build_search_criteria(
    side: Side,
    query: str | None = None,
    zorgsoort: str | None = None,
    kwalificaties: Sequence[str] | None = None,
    plaats: str | None = None,
    postcode: str | None = None,
    kvknummer: str | None = None,
    include_ended: bool = False,
) -> SearchCriteria:
    """Normalize and validate before any network I/O.

    ``limit`` and ``include_ended`` are not criteria.
    """
    if side not in ("zorgverlener", "organisatie"):
        raise InvalidInput(f"Unknown side {side!r}; expected zorgverlener or organisatie.")

    cleaned = {
        "query": _clean(query),
        "zorgsoort": _clean(zorgsoort),
        "plaats": _clean(plaats),
        "postcode": _clean_postcode(postcode),
        "kvknummer": _clean(kvknummer),
    }

    if side == "zorgverlener":
        supplied = [name for name in _ORGANISATIE_ONLY if cleaned[name] is not None]
        if supplied:
            raise InvalidInput(
                f"{', '.join(supplied)} {'applies' if len(supplied) == 1 else 'apply'} to "
                "organisation search only; use agb_search_organisaties."
            )

    zorgsoort_code = codes.validate_zorgsoort(side, cleaned["zorgsoort"])
    kwalificatie_codes = codes.validate_kwalificaties(side, zorgsoort_code, kwalificaties)

    if side == "zorgverlener":
        if cleaned["query"] is None:
            raise InvalidInput("query is required: pass an AGB-code or a name to search for.")
    elif not any(
        (cleaned["query"], *(cleaned[name] for name in _ORGANISATIE_ONLY), zorgsoort_code, kwalificatie_codes)
    ):
        raise InvalidInput(
            "Organisation search needs at least one criterion: query, plaats, postcode, "
            "kvknummer, zorgsoort or kwalificaties."
        )

    return SearchCriteria(
        side=side,
        query=cleaned["query"],
        zorgsoort=zorgsoort_code,
        kwalificaties=kwalificatie_codes,
        plaats=cleaned["plaats"],
        postcode=cleaned["postcode"],
        kvknummer=cleaned["kvknummer"],
        include_ended=include_ended,
    )


def record_url(record_type: RecordType, tail: str) -> str:
    return f"{RECORD_URL_PREFIX}{record_type}-{tail}"


class AgbService:
    def __init__(self, client: AgbClient) -> None:
        self._client = client

    async def search(self, criteria: SearchCriteria, limit: int) -> SearchResponse:
        page = await self._client.search(criteria)
        parsed = parse_search(page)
        self._check_completeness(parsed)

        deduped = _dedupe_rows(parsed.rows)
        # A future einddatum is not yet in effect: still active.
        as_of = source_date(page.fetched_at)
        matching = [row for row in deduped if criteria.include_ended or not has_ended(row.einddatum, as_of)]
        results = matching[:limit]

        response_type = OrganisatieSearchResponse if criteria.side == "organisatie" else SearchResponse
        response = response_type(
            results=results,
            returned_count=len(results),
            source_total=parsed.source_total,
            ended_hidden=len(deduped) - len(matching),
            applied_filters=_applied_filters(criteria),
            has_more=len(matching) > limit,
            source_truncated=_source_truncated(parsed),
        )
        logger.info(
            "op=search side=%s rows=%d deduped=%d matching=%d ended_hidden=%d returned=%d source_total=%s truncated=%s",
            criteria.side,
            parsed.raw_row_count,
            len(deduped),
            len(matching),
            response.ended_hidden,
            response.returned_count,
            parsed.source_total,
            response.source_truncated,
        )
        return response

    @staticmethod
    def _check_completeness(parsed: ParsedSearchPage) -> None:
        """Below the render cap every match is rendered, so a count mismatch means a misread page.

        At the cap, no count and no marker is no evidence of completeness.
        """
        if parsed.cap_marker:
            return
        if parsed.raw_row_count >= RENDER_CAP:
            if parsed.source_total is None:
                raise ParseError(
                    f"search page rendered {parsed.raw_row_count} rows at the {RENDER_CAP}-row "
                    "cap with no result count and no cap marker: completeness is indeterminate"
                )
            return
        if parsed.source_total is not None and parsed.source_total != parsed.raw_row_count:
            raise ParseError(
                f"search page claims {parsed.source_total} results but rendered "
                f"{parsed.raw_row_count} rows below the {RENDER_CAP}-row cap"
            )

    async def get_record(
        self,
        agbcode: str,
        record_type: RecordType | None = None,
        sections: Sequence[RecordSection] | None = None,
    ) -> RecordResponse:
        """Probes detail URLs: search cannot do this, as an onderneming code matches its vestigingen."""
        code = (agbcode or "").strip()
        if not (len(code) == 8 and code.isascii() and code.isdigit()):
            raise InvalidInput(f"agbcode must be eight digits, got {agbcode!r}.")
        if record_type is not None and record_type not in RECORD_TYPES:
            raise InvalidInput(f"Unknown record_type {record_type!r}; expected zorgverlener, onderneming or vestiging.")
        wanted = list(DEFAULT_SECTIONS) if sections is None else list(sections)

        found: list[tuple[RecordIdentity, SourcePage]] = []
        for probe_type in RECORD_TYPES if record_type is None else (record_type,):
            match = await self._probe(probe_type, record_url(probe_type, code), code)
            if match is None and probe_type == "vestiging":
                # Fallback in case plain digits stop resolving.
                match = await self._probe(
                    "vestiging",
                    record_url("vestiging", encode_vestiging_slug(code)),
                    code,
                )
            if match is not None:
                found.append(match)

        unique = _dedupe_identities(found)
        logger.info(
            "op=get_record probed=%s matches=%d",
            record_type or "all",
            len(unique),
        )
        if not unique:
            return RecordResponse(outcome="not_found")
        if len(unique) == 1:
            identity, page = unique[0]
            record: Record = parse_record(page, identity, wanted)
            return RecordResponse(outcome="found", record=record)
        return RecordResponse(
            outcome="ambiguous",
            candidates=[
                SearchResult(
                    record_type=identity.record_type,
                    naam=identity.naam,
                    agbcode=identity.agbcode,
                    source_url=page.url,
                )
                for identity, page in unique
            ],
        )

    async def _probe(
        self,
        record_type: RecordType,
        url: str,
        code: str,
    ) -> tuple[RecordIdentity, SourcePage] | None:
        """``None`` means recognized absence only; anything else unverified raises."""
        page = await self._client.fetch_record(url)
        if classify_record_page(page) == "not_found":
            return None
        identity = parse_record_identity(page, record_type, code)
        return identity, page


def _dedupe_rows(rows: Sequence[SearchResult]) -> list[SearchResult]:
    seen: set[tuple[str, str]] = set()
    unique: list[SearchResult] = []
    for row in rows:
        key = (row.record_type, row.agbcode)
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def _dedupe_identities(
    matches: Sequence[tuple[RecordIdentity, SourcePage]],
) -> list[tuple[RecordIdentity, SourcePage]]:
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[RecordIdentity, SourcePage]] = []
    for identity, page in matches:
        key = (identity.record_type, identity.agbcode)
        if key in seen:
            continue
        seen.add(key)
        unique.append((identity, page))
    return unique


def _source_truncated(parsed: ParsedSearchPage) -> bool:
    """The cap marker is authoritative; count above rows is a fallback, at the cap only."""
    if parsed.cap_marker:
        return True
    return (
        parsed.source_total is not None
        and parsed.source_total > parsed.raw_row_count
        and parsed.raw_row_count >= RENDER_CAP
    )


def _applied_filters(criteria: SearchCriteria) -> AppliedFilters:
    common = {
        "query": criteria.query,
        "zorgsoort": criteria.zorgsoort,
        "kwalificaties": list(criteria.kwalificaties) or None,
        "include_ended": criteria.include_ended,
    }
    if criteria.side == "organisatie":
        return OrganisatieFilters(
            **common,
            plaats=criteria.plaats,
            postcode=criteria.postcode,
            kvknummer=criteria.kvknummer,
        )
    return AppliedFilters(**common)
