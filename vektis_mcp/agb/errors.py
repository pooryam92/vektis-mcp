from __future__ import annotations


class AgbError(Exception):
    pass


class InvalidInput(AgbError):
    pass


class SourceUnavailable(AgbError):
    pass


class SourceBlocked(AgbError):
    pass


class SessionExpired(AgbError):
    """The client restarts once."""


class ParseError(AgbError):
    pass
