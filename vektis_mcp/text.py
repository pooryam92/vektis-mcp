"""Text cleanup shared by the search inputs and the code tables."""

from __future__ import annotations

import unicodedata


def drop_format_chars(value: str) -> str:
    """Drop invisible format characters (zero-width space, BOM, word joiner, ...)."""
    return "".join(char for char in value if unicodedata.category(char) != "Cf")
