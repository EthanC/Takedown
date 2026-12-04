"""Exception hierarchy shared across Takedown.

Every failure Takedown expects is raised as a ``TakedownError`` subclass, so callers
can handle one notice or one run without catching unrelated programming errors.
"""

from typing import Self


class TakedownError(Exception):
    """Base class for all errors raised intentionally by Takedown."""


class ConfigError(TakedownError):
    """The configuration is missing, malformed, or invalid."""


class StorageError(TakedownError):
    """The SQLite database could not be read or written, or belongs elsewhere."""


class FetchError(TakedownError):
    """GitHub could not be reached or returned an error."""

    def __init__(
        self: Self,
        url: str,
        reason: str,
        *,
        status: int | None = None,
        unavailable: bool = False,
    ) -> None:
        """Describe a failed request.

        Args:
            url: The URL that was requested, without credentials.
            reason: A short, human-readable description of the failure.
            status: The HTTP status code, when a response was received.
            unavailable: GitHub is down, unreachable, or rate limiting Takedown,
                so other requests in this run would fail too.
        """
        self.url: str = url
        self.reason: str = reason
        self.status: int | None = status
        self.unavailable: bool = unavailable

        super().__init__(f"GET {url} failed: {reason}")


class PayloadError(TakedownError):
    """GitHub responded, but not with the data Takedown expected."""
