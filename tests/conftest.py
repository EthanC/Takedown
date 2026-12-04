"""Shared fixtures: a fake GitHub repository, a fake notifier, and a database."""

import hashlib
import os
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self, override
lazy from collections.abc import Callable, Generator, Iterator
lazy from pathlib import Path

import pytest
from loguru import logger

from takedown.config import FileSettings, InstanceSettings
from takedown.database import Database
from takedown.errors import FetchError
from takedown.github import Entry, GitHub, Head
from takedown.notifier import Delivery, Message, Outcome

WEBHOOK_A: str = "https://discord.com/api/webhooks/1/token-a"
WEBHOOK_B: str = "https://discord.com/api/webhooks/2/token-b"
NOW: datetime = datetime(2026, 12, 3, 12, tzinfo=UTC)


def sha(text: str) -> str:
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()


class FakeGitHub(GitHub):
    """A repository held in memory. Each ``commit()`` creates a new head."""

    def __init__(self: Self, files: dict[str, str] | None = None) -> None:
        super().__init__("github/dmca")
        self.snapshots: dict[str, dict[str, str]] = {}
        self.files: dict[str, str] = {}
        self.head_sha: str = ""
        self.calls: list[str] = []
        self.raw_failures: set[str] = set()
        """Notices whose download fails on its own (GitHub is otherwise up)."""
        self.down: bool = False
        """Every request fails as if GitHub were unavailable."""
        self.published: datetime | None = NOW - timedelta(hours=1)
        self.commit(files or {})

    def commit(self: Self, files: dict[str, str]) -> str:
        self.files = dict(files)
        self.head_sha = sha(f"commit {len(self.snapshots)}")
        self.snapshots[self.head_sha] = self.files

        return self.head_sha

    def change(
        self: Self, add: dict[str, str] | None = None, remove: tuple[str, ...] = ()
    ) -> str:
        files: dict[str, str] = {
            p: c for p, c in self.files.items() if p not in remove
        } | (add or {})

        return self.commit(files)

    def _tree_sha(self: Self, prefix: str) -> str:
        base: str = f"{prefix}/" if prefix else ""
        listing: str = "\n".join(
            f"{p}:{sha(c)}" for p, c in sorted(self.files.items()) if p.startswith(base)
        )

        return sha(f"tree {prefix}\n{listing}")

    def _entries(self: Self, prefix: str) -> list[Entry]:
        """Every entry below ``prefix``, with full paths."""
        base: str = f"{prefix}/" if prefix else ""
        entries: dict[str, Entry] = {}

        for path, content in sorted(self.files.items()):
            if not path.startswith(base):
                continue

            parts: list[str] = path[len(base) :].split("/")

            for depth in range(1, len(parts)):
                directory: str = base + "/".join(parts[:depth])
                entries[directory] = Entry(
                    path=directory, sha=self._tree_sha(directory), kind="tree"
                )

            entries[path] = Entry(path=path, sha=sha(content), kind="blob")

        return list(entries.values())

    def _outage(self: Self, url: str) -> None:
        if self.down:
            raise FetchError(url, "HTTP 503", status=503, unavailable=True)

    @override
    def head(self: Self) -> Head:
        self.calls.append("head")
        self.requests += 1
        self._outage("https://api.example/commits/HEAD")

        return Head(sha=self.head_sha, tree_sha=self._tree_sha(""))

    @override
    def tree(self: Self, sha: str) -> list[Entry]:
        self.calls.append(f"tree {sha}")
        self.requests += 1
        self._outage("https://api.example/git/trees")
        assert sha == self._tree_sha(""), "only the root is listed non-recursively"

        return [e for e in self._entries("") if "/" not in e.path]

    @override
    def walk(self: Self, sha: str, prefix: str = "") -> list[Entry]:
        self.calls.append(f"walk {prefix or '/'}")
        self.requests += 1
        self._outage("https://api.example/git/trees")
        assert sha == self._tree_sha(prefix), f"stale tree SHA for {prefix!r}"

        return self._entries(prefix)

    @override
    def raw(self: Self, path: str, commit: str) -> str:
        self.calls.append(f"raw {path}")
        url: str = f"https://raw.example/{path}"
        self._outage(url)

        if path in self.raw_failures:
            raise FetchError(url, "HTTP 404", status=404)

        return self.snapshots[commit][path]

    @override
    def published_at(self: Self, path: str, commit: str) -> datetime:
        self.calls.append(f"published {path}")
        self.requests += 1
        url: str = "https://api.example/commits"
        self._outage(url)

        if self.published is None:
            raise FetchError(url, "HTTP 422", status=422)

        return self.published


@dataclass
class FakeNotifier:
    """Records messages and answers with scripted outcomes per webhook."""

    sent: list[tuple[str, Message]] = field(default_factory=list)
    outcomes: dict[str, list[Outcome]] = field(default_factory=dict)

    def send(self: Self, webhook_url: str, message: Message) -> Delivery:
        self.sent.append((webhook_url, message))
        script: list[Outcome] = self.outcomes.get(webhook_url, [])
        outcome: Outcome = script.pop(0) if script else Outcome.DELIVERED

        return Delivery(outcome, detail=None if outcome is Outcome.DELIVERED else "x")

    def urls(self: Self) -> list[str]:
        return [url for url, _ in self.sent]


def instance(**options: Any) -> InstanceSettings:  # noqa: ANN401
    values: dict[str, Any] = {"webhook_urls": [WEBHOOK_A], "keywords": ["acme"]}

    return InstanceSettings.model_validate(values | options)


def settings(*instances: InstanceSettings) -> FileSettings:
    return FileSettings(instances=list(instances) or [instance()])


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the developer's .env and TAKEDOWN_* variables."""
    monkeypatch.chdir(tmp_path)

    for name in list(os.environ):
        if name.startswith("TAKEDOWN_"):
            monkeypatch.delenv(name)


@pytest.fixture
def database(tmp_path: Path) -> Generator[Database]:
    db: Database = Database(tmp_path / "data" / "takedown.db")

    yield db

    db.close()


@pytest.fixture
def logs() -> Iterator[list[tuple[str, str]]]:
    """Capture Loguru records as ``(level, message)``."""
    records: list[tuple[str, str]] = []
    handler: int = logger.add(
        lambda m: records.append((m.record["level"].name, m.record["message"])),
        level="TRACE",
    )

    yield records

    logger.remove(handler)


@dataclass
class Exchange:
    """One request a ``LoopbackServer`` received."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


class LoopbackServer:
    """A local HTTP server answering from a routing function."""

    def __init__(self: Self, route: Callable[[Exchange], Reply]) -> None:
        self.route: Callable[[Exchange], Reply] = route
        self.exchanges: list[Exchange] = []
        server: LoopbackServer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self: Self) -> None:
                length: int = int(self.headers.get("Content-Length") or 0)
                exchange: Exchange = Exchange(
                    method=self.command,
                    path=self.path,
                    headers={k.lower(): v for k, v in self.headers.items()},
                    body=self.rfile.read(length),
                )
                server.exchanges.append(exchange)
                reply: Reply = server.route(exchange)
                self.send_response(reply.status)

                for key, value in reply.headers.items():
                    self.send_header(key, value)

                self.send_header("Content-Length", str(len(reply.body)))
                self.end_headers()
                self.wfile.write(reply.body)

            def do_GET(self: Self) -> None:
                self._handle()

            def do_POST(self: Self) -> None:
                self._handle()

            @override
            def log_message(self: Self, format: str, *args: Any) -> None:
                pass

        self.httpd: ThreadingHTTPServer = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread: threading.Thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self.thread.start()

    @property
    def url(self: Self) -> str:
        host, port = self.httpd.server_address[:2]

        return f"http://{host!s}:{port}"

    def close(self: Self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def serve() -> Iterator[Callable[[Callable[[Exchange], Reply]], LoopbackServer]]:
    servers: list[LoopbackServer] = []

    def start(route: Callable[[Exchange], Reply]) -> LoopbackServer:
        server: LoopbackServer = LoopbackServer(route)
        servers.append(server)

        return server

    yield start

    for server in servers:
        server.close()
