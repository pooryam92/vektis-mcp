from __future__ import annotations

import unicodedata


def drop_format_chars(value: str) -> str:
    return "".join(char for char in value if unicodedata.category(char) != "Cf")
