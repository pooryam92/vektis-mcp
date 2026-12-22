"""Async source client: transport only, parsing is ``parsers.py``'s job.

Source behaviour it relies on: docs/agb-source-notes.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

import anyio
import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..settings import Settings
from .constants import BASE_URL, FORM_URL, RESULTS_URL
from .errors import (
    AgbError,
    InvalidInput,
    ParseError,
    SessionExpired,
    SourceBlocked,
    SourceUnavailable,
)
from .pacing import Pacer
from .types import SearchCriteria, SourcePage

__all__ = ["AgbClient", "Pacer"]

logger = logging.getLogger("vektis_mcp.agb.client")

#: The source needs exactly one.
MAX_REDIRECTS = 3
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_JITTER_FRACTION = 0.25
#: Nothing here identifies the tool.
ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ACCEPT_LANGUAGE = "nl-NL,nl;q=0.9,en;q=0.8"

SOURCE_SCHEME = urlsplit(BASE_URL).scheme
SOURCE_HOST = urlsplit(BASE_URL).netloc
RECORD_PATH_PREFIX = "/agb-register/"

SESSION_EXPIRED_STATUS = 419
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
#: Also seen as a 403 body on some deployments.
EXPIRED_MARKER = "page expired"
#: No reCAPTCHA marker: the real search form always mounts it.
CHALLENGE_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "cf-browser-verification",
    "__cf_chl_",
    "checking if the site connection is secure",
)
#: Match only the heading: results pages echo the search term.
VEKTIS_BLOCK_HEADING_MARKER = "foutcode 606"


FORM_FIELD_ARGUMENTS = {"agbcode": "query", "kwalificaties[]": "kwalificaties"}
REJECTED_PLAATS_HINT = (
    "The register rejects apostrophes, hyphens and accented letters in plaats; "
    "search part of the name, e.g. 'Hertogenbosch' for 's-Hertogenbosch or 'Leur' "
    "for Etten-Leur."
)
REJECTED_VALUE_HINT = "Retry with a simpler spelling, without accents or punctuation."
REJECTED_CODE_HINT = (
    "Check the code: agb_lookup_codes lists valid zorgsoort and kwalificatie codes, "
    "postcode is four digits and two optional letters, kvknummer up to 12 digits."
)
#: Any other rejected argument is a code field.
REJECTION_HINTS = {"plaats": REJECTED_PLAATS_HINT, "query": REJECTED_VALUE_HINT}

ZORGPARTIJTYPE = {
    "zorgverlener": "zorgverlener",
    "organisatie": "onderneming,vestiging",
}


class _Transient(Exception):
    """A fresh transaction may survive this."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _bare(url: str) -> str:
    split = urlsplit(url)
    return urlunsplit((split.scheme, split.netloc, split.path, split.query, ""))


class AgbClient:
    """One ``httpx.AsyncClient`` per call, so cookies and the CSRF token never outlive it."""

    def __init__(
        self,
        settings: Settings,
        pacer: Pacer,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._pacer = pacer
        self._transport = transport
        self._now = now or _utc_now
        # The pacer's clock, so a fake clock drives backoff and deadlines too.
        self._clock = pacer.clock
        self._sleep = pacer.sleep

    async def search(self, criteria: SearchCriteria) -> SourcePage:
        if criteria.side not in ZORGPARTIJTYPE:
            raise InvalidInput(f"unknown search side {criteria.side!r}")
        return await self._run(
            "search",
            lambda attempt, deadline: self._search_once(criteria, attempt, deadline),
        )

    async def fetch_record(self, url: str) -> SourcePage:
        """A ``404`` is returned, not raised."""
        target = self._source_url(
            url,
            error=InvalidInput,
            what="detail URL",
            require_record_path=True,
        )
        return await self._run(
            "fetch_record",
            lambda attempt, deadline: self._fetch_record_once(target, attempt, deadline),
        )

    async def _run(
        self,
        op: str,
        transaction: Callable[[int, float], Awaitable[SourcePage]],
    ) -> SourcePage:
        started = self._clock()
        deadline = started + self._settings.tool_deadline_seconds
        attempt = 0
        retries_used = 0
        expiry_restarts = 0
        while True:
            attempt += 1
            try:
                page = await transaction(attempt, deadline)
            except SessionExpired as exc:
                if expiry_restarts >= 1:
                    raise SourceUnavailable(
                        f"{op}: the source expired the session twice in a row after {attempt} attempts ({exc})"
                    ) from exc
                expiry_restarts += 1
                logger.info(
                    "op=%s event=session_expired attempt=%d restarting=1",
                    op,
                    attempt,
                )
                continue
            except _Transient as exc:
                if retries_used >= self._settings.max_retries:
                    raise SourceUnavailable(
                        f"{op}: no usable response after {attempt} attempts ({exc.message})"
                    ) from exc
                retries_used += 1
                logger.info(
                    "op=%s event=retry attempt=%d retries_used=%d reason=%s",
                    op,
                    attempt,
                    retries_used,
                    exc.message,
                )
                await self._backoff(retries_used, exc.retry_after, deadline, op)
                continue
            logger.info(
                "op=%s event=ok attempts=%d status=%d latency_ms=%d",
                op,
                attempt,
                page.status_code,
                int((self._clock() - started) * 1000),
            )
            return page

    async def _backoff(
        self,
        retries_used: int,
        retry_after: float | None,
        deadline: float,
        op: str,
    ) -> None:
        if retry_after is not None:
            delay = retry_after
        else:
            base = BACKOFF_BASE_SECONDS * (2 ** (retries_used - 1))
            delay = base + random.uniform(0, base * BACKOFF_JITTER_FRACTION)
        remaining = self._remaining(deadline)
        if delay >= remaining:
            raise SourceUnavailable(
                f"{op}: the {self._settings.tool_deadline_seconds:g}s deadline leaves "
                f"no room for a {delay:.1f}s backoff"
            )
        logger.info("op=%s event=backoff seconds=%.2f", op, delay)
        await self._sleep(delay)

    async def _search_once(
        self,
        criteria: SearchCriteria,
        attempt: int,
        deadline: float,
    ) -> SourcePage:
        async with self._transaction() as client:
            form = await self._request(
                client,
                "GET",
                FORM_URL,
                op="search",
                step="form",
                attempt=attempt,
                deadline=deadline,
            )
            form = await self._follow(client, form, op="search", attempt=attempt, deadline=deadline)
            if form.status_code != 200:
                raise SourceUnavailable(f"search: the search form answered {form.status_code}")
            token = self._extract_token(form.text)
            posted = await self._request(
                client,
                "POST",
                RESULTS_URL,
                op="search",
                step="post",
                attempt=attempt,
                deadline=deadline,
                data=self.search_fields(criteria, token),
                referer=FORM_URL,
            )
            raw_location = posted.headers.get("location") if posted.is_redirect else None
            if raw_location:
                location = _bare(urljoin(str(posted.request.url), raw_location))
                if location == FORM_URL:
                    # Rejected input and a lost session both redirect here; only the form tells which.
                    bounced = await self._request(
                        client,
                        "GET",
                        FORM_URL,
                        op="search",
                        step="form_check",
                        attempt=attempt,
                        deadline=deadline,
                        referer=FORM_URL,
                    )
                    self._raise_if_rejected(bounced.text)
                    raise SessionExpired("the search POST redirected back to the search form")
            final = await self._follow(
                client,
                posted,
                op="search",
                attempt=attempt,
                deadline=deadline,
                referer=FORM_URL,
            )
            final_url = _bare(str(final.request.url))
            if final_url == FORM_URL:
                # Landing on the form means a lost session, unless it flags a field.
                self._raise_if_rejected(final.text)
                raise SessionExpired("the search redirected back to the search form")
            if final.status_code != 200:
                raise SourceUnavailable(f"search: the results page answered {final.status_code}")
            return self._page(final, final_url)

    async def _fetch_record_once(
        self,
        url: str,
        attempt: int,
        deadline: float,
    ) -> SourcePage:
        """Detail pages are sessionless."""
        async with self._transaction() as client:
            response = await self._request(
                client,
                "GET",
                url,
                op="fetch_record",
                step="record",
                attempt=attempt,
                deadline=deadline,
                allow_not_found=True,
            )
            final = await self._follow(
                client,
                response,
                op="fetch_record",
                attempt=attempt,
                deadline=deadline,
                allow_not_found=True,
            )
            if final.status_code not in (200, 404):
                raise SourceUnavailable(f"fetch_record: the detail page answered {final.status_code}")
            return self._page(final, _bare(str(final.request.url)))

    @staticmethod
    def search_fields(criteria: SearchCriteria, token: str) -> dict[str, object]:
        """The POST body, in the form's order.

        The list encodes as a repeated ``kwalificaties[]`` key.
        """
        fields: dict[str, object] = {
            "_token": token,
            "zorgpartijtype": ZORGPARTIJTYPE[criteria.side],
            "agbcode": criteria.query or "",
            "zorgsoort": criteria.zorgsoort or "",
        }
        if criteria.kwalificaties:
            fields["kwalificaties[]"] = list(criteria.kwalificaties)
        if criteria.side == "organisatie":
            fields["plaats"] = criteria.plaats or ""
            fields["postcode"] = criteria.postcode or ""
            fields["kvknummer"] = criteria.kvknummer or ""
        return fields

    @staticmethod
    def _raise_if_rejected(html: str) -> None:
        """Only the ``is-invalid`` class counts: every input has the feedback text."""
        rejected: dict[str, str] = {}
        for node in HTMLParser(html).css("input[name], select[name], textarea[name]"):
            if "is-invalid" not in (node.attributes.get("class") or "").split():
                continue
            name = node.attributes.get("name") or ""
            feedback = node.next
            while feedback is not None and feedback.tag.startswith("-"):
                feedback = feedback.next
            text = ""
            if feedback is not None and "invalid-feedback" in (feedback.attributes.get("class") or "").split():
                text = " ".join(feedback.text().split())
            rejected.setdefault(FORM_FIELD_ARGUMENTS.get(name, name), text)
        if not rejected:
            return
        # Quote the source's feedback, never echo the value.
        details = "; ".join(f"{arg}: '{text}'" if text else f"{arg}." for arg, text in rejected.items())
        hints = dict.fromkeys(REJECTION_HINTS.get(arg, REJECTED_CODE_HINT) for arg in rejected)
        raise InvalidInput(f"Vektis rejected {details} {' '.join(hints)}")

    @staticmethod
    def _extract_token(html: str) -> str:
        """The form input, never the head meta tag, which differs."""
        node = HTMLParser(html).css_first('input[name="_token"]')
        token = (node.attributes.get("value") or "").strip() if node is not None else ""
        if not token:
            raise ParseError("the search form carried no _token input")
        return token

    @contextlib.asynccontextmanager
    async def _transaction(self) -> AsyncIterator[httpx.AsyncClient]:
        client = self._new_client()
        try:
            yield client
        finally:
            # Explicit: AsyncClient.__aexit__ does not call aclose(). Shielded: on a cancelled
            # tool call the first await would re-raise and leak the connection.
            with anyio.CancelScope(shield=True):
                await client.aclose()

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(self._settings.http_timeout_seconds),
            headers={
                "User-Agent": self._settings.user_agent,
                "Accept": ACCEPT,
                "Accept-Language": ACCEPT_LANGUAGE,
                "Upgrade-Insecure-Requests": "1",
            },
            transport=self._transport,
        )

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        op: str,
        step: str,
        attempt: int,
        deadline: float,
        data: dict[str, object] | None = None,
        referer: str | None = None,
        allow_not_found: bool = False,
    ) -> httpx.Response:
        target = self._source_url(url, error=SourceUnavailable, what="request URL")
        await self._acquire_slot(deadline, op)
        headers = {"Referer": referer} if referer else None
        remaining = self._remaining(deadline)
        if remaining <= 0:
            raise self._deadline_exceeded(op)
        started = self._clock()
        try:
            async with asyncio.timeout(remaining):
                response = await client.request(method, target, data=data, headers=headers)
        except TimeoutError as exc:
            if self._remaining(deadline) <= 0:
                raise self._deadline_exceeded(op) from exc
            raise _Transient(f"{step} request exceeded the remaining budget") from exc
        except (httpx.TransportError, httpx.DecodingError) as exc:
            # DecodingError (corrupt compressed body) is no TransportError.
            raise _Transient(f"{step} request failed: {type(exc).__name__}") from exc
        logger.info(
            "op=%s step=%s attempt=%d status=%d latency_ms=%d",
            op,
            step,
            attempt,
            response.status_code,
            int((self._clock() - started) * 1000),
        )
        try:
            self._classify(response, allow_not_found=allow_not_found)
        except SourceBlocked:
            await self._pacer.pause()
            raise
        return response

    async def _follow(
        self,
        client: httpx.AsyncClient,
        response: httpx.Response,
        *,
        op: str,
        attempt: int,
        deadline: float,
        referer: str | None = None,
        allow_not_found: bool = False,
    ) -> httpx.Response:
        hops = 0
        while response.is_redirect:
            if hops >= MAX_REDIRECTS:
                raise SourceUnavailable(f"{op}: the source kept redirecting after {MAX_REDIRECTS} hops")
            hops += 1
            location = response.headers.get("location")
            if not location:
                raise SourceUnavailable(f"{op}: the source answered {response.status_code} without a Location")
            target = urljoin(str(response.request.url), location)
            response = await self._request(
                client,
                "GET",
                target,
                op=op,
                step="redirect",
                attempt=attempt,
                deadline=deadline,
                referer=referer,
                allow_not_found=allow_not_found,
            )
        return response

    async def _acquire_slot(self, deadline: float, op: str) -> None:
        remaining = self._remaining(deadline)
        if remaining <= 0:
            raise self._deadline_exceeded(op)
        try:
            async with asyncio.timeout(remaining):
                await self._pacer.wait(remaining)
        except TimeoutError as exc:
            raise self._deadline_exceeded(op) from exc
        if self._remaining(deadline) <= 0:
            raise self._deadline_exceeded(op)

    def _classify(self, response: httpx.Response, *, allow_not_found: bool) -> None:
        status = response.status_code
        if status == SESSION_EXPIRED_STATUS:
            raise SessionExpired("the source answered 419 Page Expired")
        if status == 403:
            if self._has_marker(response, EXPIRED_MARKER):
                raise SessionExpired("the source answered 403 with the Page Expired page")
            raise SourceBlocked("the source answered 403")
        if status in RETRYABLE_STATUSES:
            raise _Transient(
                f"the source answered {status}",
                retry_after=self._retry_after(response),
            )
        if status == 200:
            if self._vektis_block_marker(response):
                # Never retried: more requests only prolong the block.
                raise SourceBlocked(
                    "Vektis answered with its error page 'foutcode 606', which it "
                    "serves to clients it has blocked for sending too many requests. "
                    "Do not retry right away; wait a while (the block can last hours)."
                )
            if self._challenge_marker(response):
                raise SourceBlocked("the source answered with a challenge page")
            return
        if response.is_redirect:
            return
        if status == 404 and allow_not_found:
            return
        raise SourceUnavailable(f"the source answered {status}")

    @staticmethod
    def _has_marker(response: httpx.Response, marker: str) -> bool:
        try:
            return marker in response.text.lower()
        except (UnicodeDecodeError, httpx.ResponseNotRead):  # pragma: no cover
            return False

    @classmethod
    def _challenge_marker(cls, response: httpx.Response) -> bool:
        return cls._html_contains_any(response, CHALLENGE_MARKERS)

    @staticmethod
    def _vektis_block_marker(response: httpx.Response) -> bool:
        if "html" not in response.headers.get("content-type", "text/html").lower():
            return False
        try:
            body = response.text
        except (UnicodeDecodeError, httpx.ResponseNotRead):  # pragma: no cover
            return False
        lowered = body.lower()
        # Cheap pre-check; words apart, as the heading may wrap.
        if "foutcode" not in lowered or "606" not in lowered:
            return False
        return any(
            VEKTIS_BLOCK_HEADING_MARKER in " ".join(heading.text().lower().split())
            for heading in HTMLParser(body).css("h1")
        )

    @staticmethod
    def _html_contains_any(response: httpx.Response, markers: tuple[str, ...]) -> bool:
        if "html" not in response.headers.get("content-type", "text/html").lower():
            return False
        try:
            body = response.text.lower()
        except (UnicodeDecodeError, httpx.ResponseNotRead):  # pragma: no cover
            return False
        return any(marker in body for marker in markers)

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("retry-after")
        if raw is None:
            return None
        try:
            seconds = float(raw.strip())
        except ValueError:
            # An HTTP-date falls back to the normal backoff.
            return None
        if not math.isfinite(seconds):
            return None  # "nan" and "inf" parse, but cannot be slept
        return max(seconds, 0.0)

    def _page(self, response: httpx.Response, url: str) -> SourcePage:
        return SourcePage(
            html=response.text,
            url=url,
            fetched_at=self._now(),
            status_code=response.status_code,
        )

    @staticmethod
    def _source_url(
        url: str,
        *,
        error: type[AgbError],
        what: str,
        require_record_path: bool = False,
    ) -> str:
        split = urlsplit(url)
        if split.scheme != SOURCE_SCHEME or split.netloc != SOURCE_HOST:
            # Origin only: never the query or a code.
            raise error(
                f"{what} must be on {SOURCE_SCHEME}://{SOURCE_HOST}, "
                f"got {split.scheme or '(none)'}://{split.netloc or '(none)'}"
            )
        if require_record_path and not split.path.startswith(RECORD_PATH_PREFIX):
            raise error(f"{what} must be a path under {RECORD_PATH_PREFIX}")
        return urlunsplit((split.scheme, split.netloc, split.path, split.query, ""))

    def _remaining(self, deadline: float) -> float:
        return deadline - self._clock()

    def _deadline_exceeded(self, op: str) -> SourceUnavailable:
        return SourceUnavailable(
            f"{op}: the {self._settings.tool_deadline_seconds:g}s deadline elapsed before the source answered"
        )
