"""Vestiging URL slugs: the AGB-code as ``hex(base64(code))``.

Decoding is strict: never pad or truncate to a guess.
"""

from __future__ import annotations

import base64
import binascii
import re

from .constants import CODE_LENGTH
from .errors import ParseError

__all__ = [
    "RECORD_TYPES",
    "code_from_record_url",
    "decode_vestiging_slug",
    "encode_vestiging_slug",
    "record_type_from_url",
]

RECORD_TYPES = ("zorgverlener", "onderneming", "vestiging")

_CODE_RE = re.compile(rf"^[0-9]{{{CODE_LENGTH}}}$")
_HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{2})+$")
_URL_RE = re.compile(
    r"/agb-register/(zorgverlener|onderneming|vestiging)-([^/?#]+)",
    re.IGNORECASE,
)


def decode_vestiging_slug(slug: str) -> str:
    """Decode a slug; a plain code raises too, so use `code_from_record_url` for either form."""
    raw = (slug or "").strip()
    if not raw or not _HEX_RE.match(raw):
        raise ParseError(f"vestiging slug is not even-length hex: {slug!r}")
    try:
        b64 = binascii.unhexlify(raw).decode("ascii")
        code = base64.b64decode(b64, validate=True).decode("ascii")
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ParseError(f"vestiging slug is not hex(base64(code)): {slug!r}") from exc
    if not _CODE_RE.match(code):
        raise ParseError(f"vestiging slug does not decode to {CODE_LENGTH} digits: {slug!r}")
    return code


def encode_vestiging_slug(agbcode: str) -> str:
    code = (agbcode or "").strip()
    if not _CODE_RE.match(code):
        raise ParseError(f"not an {CODE_LENGTH}-digit AGB-code: {agbcode!r}")
    return binascii.hexlify(base64.b64encode(code.encode("ascii"))).decode("ascii")


def record_type_from_url(url: str) -> str | None:
    match = _URL_RE.search(url or "")
    if not match:
        return None
    return match.group(1).lower()


def code_from_record_url(url: str) -> str:
    """The code from either URL form, or "" when unreadable."""
    match = _URL_RE.search(url or "")
    if not match:
        return ""
    tail = match.group(2)
    if _CODE_RE.match(tail):
        return tail
    try:
        return decode_vestiging_slug(tail)
    except ParseError:
        return ""
