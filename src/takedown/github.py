"""Read the DMCA repository through GitHub's REST API and raw file host."""

import time
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from typing import ClassVar, Literal, Self
from urllib.parse import quote, urlsplit
lazy from collections.abc import Callable
lazy from types import TracebackType
lazy from urllib.parse import SplitResult

import niquests
from loguru import logger
from niquests import RetryConfiguration, TimeoutConfiguration
from pydantic import BaseModel, ConfigDict, RootModel, ValidationError

from takedown import PROJECT_URL, __version__
from takedown.errors import FetchError, PayloadError

API_URL: str = "https://api.github.com"
RAW_URL: str = "https://raw.githubusercontent.com"
API_VERSION: str = "2026-03-10"
USER_AGENT: str = f"Takedown/{__version__} (+{PROJECT_URL})"

# Transient statuses retried with backoff before a request is reported as failed.
RETRY_STATUSES: frozenset[int] = frozenset({500, 502, 503, 504})

# Statuses GitHub uses for rate limits, primary (hourly) and secondary.
RATE_LIMIT_STATUSES: frozenset[int] = frozenset({403, 429})
# How long to wait on a secondary rate limit that gives no Retry-After.
SECONDARY_RATE_LIMIT_WAIT: int = 60
# How the error message of a 403 names a secondary rate limit (once called abuse
# detection), and the anchor of the documentation it links to. Casefolded.
SECONDARY_RATE_LIMIT_MESSAGES: tuple[str, ...] = (
    "secondary rate limit",
    "abuse detection",
)
SECONDARY_RATE_LIMIT_ANCHOR: str = "secondary-rate-limits"
# Secondary rate limits asking for a longer wait fail the request instead.
MAX_RATE_LIMIT_WAIT: int = 60
RATE_LIMIT_RETRIES: int = 2

CONNECT_TIMEOUT: float = 10.0
READ_TIMEOUT: float = 30.0


class _Model(BaseModel):
    """Base for GitHub responses: unknown fields are ignored."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)


class _Sha(_Model):
    sha: str


class _Committer(_Model):
    date: datetime


class _CommitDetail(_Model):
    tree: _Sha
    committer: _Committer


class _CommitDetailDate(_Model):
    committer: _Committer


class _Commit(_Model):
    sha: str
    commit: _CommitDetail


class _CommitSummary(_Model):
    sha: str
    commit: _CommitDetailDate


class _TreeEntry(_Model):
    path: str
    type: str
    sha: str


class _Tree(_Model):
    sha: str
    tree: list[_TreeEntry]
    truncated: bool = False


class _Commits(RootModel[list[_CommitSummary]]):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)


class _Error(_Model):
    """The body of an error response from the REST API."""

    message: str = ""
    documentation_url: str = ""


@dataclass(frozen=True, slots=True)
class Head:
    """The newest commit of the repository's default branch."""

    sha: str
    tree_sha: str


@dataclass(frozen=True, slots=True)
class Entry:
    """A file or directory in a Git tree."""

    path: str
    sha: str
    kind: Literal["blob", "tree"]


class GitHub:
    """A typed client for the few GitHub endpoints Takedown needs.

    The token, when given, is sent to the API host only, never to the raw file host.
    Every failure is raised as a ``FetchError`` or ``PayloadError``.
    """

    def __init__(
        self: Self,
        repository: str,
        *,
        token: str | None = None,
        api_url: str = API_URL,
        raw_url: str = RAW_URL,
        retries: int = 3,
    ) -> None:
        """Create a client.

        Args:
            repository: ``owner/name`` of the repository to read.
            token: Optional GitHub token for the REST API.
            api_url: Base URL of the REST API.
            raw_url: Base URL of the raw file host.
            retries: Retries for timeouts, connection failures, and 5xx statuses.
        """
        self.repository: str = repository
        self.api_url: str = api_url.rstrip("/")
        self.raw_url: str = raw_url.rstrip("/")
        self.requests: int = 0
        """REST API requests made so far, for logging the run's API cost."""

        self._token: str | None = token
        self.sleep: Callable[[float], None] = time.sleep
        """Waits out a secondary rate limit; replaced in tests."""
        self._session: niquests.Session = niquests.Session(
            timeout=TimeoutConfiguration(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT),
            retries=RetryConfiguration(
                total=None,
                connect=retries,
                read=retries,
                status=retries,
                other=retries,
                backoff_factor=1.0,
                backoff_max=30.0,
                backoff_jitter=1.0,
                status_forcelist=RETRY_STATUSES,
                allowed_methods=frozenset({"GET"}),
                raise_on_status=False,
                # Backoff only. A 5xx may carry a Retry-After of hours, which
                # urllib3 would sleep through before every retry.
                respect_retry_after_header=False,
            ),
            headers={"User-Agent": USER_AGENT},
        )

    def __enter__(self: Self) -> Self:
        """Return the client for use in a ``with`` block."""
        return self

    def __exit__(
        self: Self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the underlying session."""
        self.close()

    def close(self: Self) -> None:
        """Release pooled connections."""
        self._session.close()

    def head(self: Self) -> Head:
        """Find the newest commit on the default branch.

        Returns:
            The commit and its root tree.
        """
        commit: _Commit = self._api(f"/repos/{self.repository}/commits/HEAD", _Commit)

        return Head(sha=commit.sha, tree_sha=commit.commit.tree.sha)

    def tree(self: Self, sha: str) -> list[Entry]:
        """List the direct children of a tree.

        Args:
            sha: The tree's SHA.

        Returns:
            Its files and directories (submodules are skipped).
        """
        return _entries(self._tree(sha, recursive=False))

    def walk(self: Self, sha: str, prefix: str = "") -> list[Entry]:
        """List every file and directory below a tree, however deep.

        One recursive request usually suffices. If GitHub truncates the listing,
        each subdirectory is listed on its own instead.

        Args:
            sha: The tree's SHA.
            prefix: Path of the tree, prepended to every returned path.

        Returns:
            Every entry, with its full path, parents before their children.
        """
        listing: _Tree = self._tree(sha, recursive=True)
        base: str = f"{prefix}/" if prefix else ""

        if not listing.truncated:
            return [
                Entry(path=base + e.path, sha=e.sha, kind=e.kind)
                for e in _entries(listing)
            ]

        logger.info(f"GitHub truncated the listing of /{prefix}, listing it in parts")

        result: list[Entry] = []

        for entry in self.tree(sha):
            path: str = base + entry.path

            result.append(Entry(path=path, sha=entry.sha, kind=entry.kind))

            if entry.kind == "tree":
                result.extend(self.walk(entry.sha, path))

        return result

    def published_at(self: Self, path: str, commit: str) -> datetime:
        """Find when a file was last changed, up to a commit.

        Args:
            path: The file's path in the repository.
            commit: The newest commit to consider.

        Returns:
            The committer date of the newest commit that touched the file.

        Raises:
            PayloadError: No commit touched the file.
        """
        commits: list[_CommitSummary] = self._api(
            f"/repos/{self.repository}/commits",
            _Commits,
            params={"path": path, "sha": commit, "per_page": "1"},
        ).root

        if not commits:
            msg: str = f"No commit touched {path}"

            raise PayloadError(msg)

        return commits[0].commit.committer.date

    def raw(self: Self, path: str, commit: str) -> str:
        """Download a file's contents at a commit from the raw file host.

        The raw host does not count against the API rate limit.

        Args:
            path: The file's path in the repository.
            commit: The commit to read the file at.

        Returns:
            The file's contents, decoded as UTF-8 (invalid bytes are replaced).
        """
        url: str = f"{self.raw_url}/{self.repository}/{commit}/{quote(path)}"
        res: niquests.Response = self._get(url, headers={})

        return (res.content or b"").decode("utf-8", errors="replace")

    def notice_url(self: Self, path: str, commit: str) -> str:
        """Link to a file as GitHub shows it at a commit.

        Args:
            path: The file's path in the repository.
            commit: The commit to show the file at.

        Returns:
            The file's URL on github.com.
        """
        return f"https://github.com/{self.repository}/blob/{commit}/{quote(path)}"

    def _tree(self: Self, sha: str, *, recursive: bool) -> _Tree:
        return self._api(
            f"/repos/{self.repository}/git/trees/{sha}",
            _Tree,
            params={"recursive": "1"} if recursive else None,
        )

    def _api[T: BaseModel](
        self: Self,
        path: str,
        model: type[T],
        *,
        params: dict[str, str] | None = None,
    ) -> T:
        url: str = f"{self.api_url}{path}"
        headers: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        }

        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"

        self.requests += 1
        res: niquests.Response = self._get(url, headers=headers, params=params)
        body: bytes = res.content or b""

        try:
            return model.model_validate_json(body)
        except ValidationError as e:
            msg: str = (
                f"GET {_redact(url)} returned an unexpected response "
                f"({e.error_count()} validation errors)"
            )

            raise PayloadError(msg) from e

    def _get(
        self: Self,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, str] | None = None,
    ) -> niquests.Response:
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            logger.debug(f"GET {_redact(url)}")

            try:
                res: niquests.Response = self._session.get(
                    url, headers=headers, params=params
                )
            except niquests.Timeout as e:
                raise FetchError(_redact(url), "timed out", unavailable=True) from e
            except niquests.RequestException as e:
                raise FetchError(_redact(url), _describe(e), unavailable=True) from e

            if res.ok:
                return res

            status: int = res.status_code or 0
            wait: int | None = _secondary_wait(res)

            if (
                wait is not None
                and wait <= MAX_RATE_LIMIT_WAIT
                and attempt < RATE_LIMIT_RETRIES
            ):
                logger.info(
                    f"GitHub asked Takedown to slow down; retrying {_redact(url)} "
                    f"in {wait} seconds"
                )
                self.sleep(wait)

                continue

            raise FetchError(
                _redact(url),
                _reason(res, wait),
                status=status,
                unavailable=status >= HTTPStatus.INTERNAL_SERVER_ERROR
                or _primary_exhausted(res)
                or wait is not None,
            )

        msg: str = "unreachable"

        raise AssertionError(msg)


def _entries(listing: _Tree) -> list[Entry]:
    """Keep files and directories, skipping submodules."""
    entries: list[Entry] = []

    for e in listing.tree:
        if e.type == "blob":
            entries.append(Entry(path=e.path, sha=e.sha, kind="blob"))
        elif e.type == "tree":
            entries.append(Entry(path=e.path, sha=e.sha, kind="tree"))

    return entries


def _primary_exhausted(res: niquests.Response) -> bool:
    """Check whether a response says the hourly API rate limit is used up."""
    return (
        res.status_code in RATE_LIMIT_STATUSES
        and res.headers.get("x-ratelimit-remaining") == "0"
    )


def _secondary_wait(res: niquests.Response) -> int | None:
    """Return how long a secondary rate limit asks Takedown to wait, if it is one.

    GitHub signals a secondary rate limit with 403 or 429 and a ``Retry-After``
    header, with a bare 429, or with a bare 403 whose body says so. Without the
    header, its documentation says to wait at least a minute.
    """
    if res.status_code not in RATE_LIMIT_STATUSES or _primary_exhausted(res):
        return None

    retry_after: str | None = res.headers.get("retry-after")

    if retry_after is not None and retry_after.strip().isdigit():
        return int(retry_after)

    if res.status_code == HTTPStatus.TOO_MANY_REQUESTS or _says_secondary(res):
        return SECONDARY_RATE_LIMIT_WAIT

    return None


def _says_secondary(res: niquests.Response) -> bool:
    """Check whether an error response's body names a secondary rate limit."""
    try:
        error: _Error = _Error.model_validate_json(res.content or b"")
    except ValidationError:
        return False

    message: str = error.message.casefold()

    return (
        any(marker in message for marker in SECONDARY_RATE_LIMIT_MESSAGES)
        or SECONDARY_RATE_LIMIT_ANCHOR in error.documentation_url.casefold()
    )


def _reason(res: niquests.Response, wait: int | None = None) -> str:
    """Explain a failed response, calling out rate limits."""
    status: int = res.status_code or 0

    if wait is not None:
        return f"HTTP {status}, GitHub secondary rate limit; retry after {wait} seconds"

    if _primary_exhausted(res):
        reset: str | None = res.headers.get("x-ratelimit-reset")
        when: str = (
            f", resets {datetime.fromtimestamp(int(reset)).astimezone():%H:%M %Z}"
            if reset is not None and reset.isdigit()
            else ""
        )

        return (
            f"HTTP {status}, GitHub API rate limit exhausted{when}; set "
            "TAKEDOWN_GITHUB_TOKEN to raise the limit"
        )

    return f"HTTP {status}"


def _redact(url: str) -> str:
    """Drop the query string and credentials from a URL for logs."""
    parts: SplitResult = urlsplit(url)
    host: str = parts.hostname or ""

    if parts.port is not None:
        host = f"{host}:{parts.port}"

    return f"{parts.scheme}://{host}{parts.path}"


def _describe(error: Exception, limit: int = 200) -> str:
    """Summarize a request exception in one short line."""
    detail: str = " ".join(str(error).split())

    if len(detail) > limit:
        detail = f"{detail[: limit - 1]}…"

    return f"{type(error).__name__}: {detail}" if detail else type(error).__name__
