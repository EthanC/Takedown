import logging
from typing import Any, Self
lazy from collections.abc import Callable, Iterator

import pytest
from loguru import logger

from takedown import logs
from takedown.config import LogSettings
from takedown.notice import parse
from takedown.notifier import Delivery, DiscordNotifier, Message, Outcome
from tests.conftest import NOW, Reply
lazy from tests.conftest import Exchange, LoopbackServer

type Serve = Callable[[Callable[[Exchange], Reply]], LoopbackServer]


class FakeLogger:
    def __init__(self: Self) -> None:
        self.sinks: list[tuple[object, dict[str, Any]]] = []

        self.patcher: object = None

    def configure(self: Self, *, patcher: object) -> None:
        self.patcher = patcher

    def remove(self: Self) -> None:
        self.sinks.clear()

    def add(self: Self, sink: object, **options: Any) -> int:  # noqa: ANN401
        self.sinks.append((sink, options))

        return len(self.sinks)

    def debug(self: Self, message: str) -> None:
        pass


class FakeSink:
    def __init__(self: Self, url: str) -> None:
        self.url: str = url


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeLogger:
    fake = FakeLogger()
    monkeypatch.setattr(logs, "logger", fake)
    monkeypatch.setattr(logs, "DiscordSink", FakeSink)

    return fake


def test_console_only_by_default(fake: FakeLogger) -> None:
    logs.configure_logging(LogSettings())

    ((_, options),) = fake.sinks
    assert options["level"] == "INFO"
    assert options["diagnose"] is False
    assert fake.patcher is logs.redact


def test_discord_forwarding(fake: FakeLogger) -> None:
    logs.configure_logging(
        LogSettings.model_validate(
            {"discord_webhook_url": "https://discord.com/api/webhooks/9/z"}
        )
    )

    _, (sink, options) = fake.sinks
    assert isinstance(sink, FakeSink)
    assert sink.url == "https://discord.com/api/webhooks/9/z"
    assert options["level"] == "WARNING"
    assert options["enqueue"] is True
    assert options["filter"] is logs.forwardable


@pytest.mark.parametrize(
    ("name", "forwarded"),
    [
        ("takedown.runner", True),
        ("clyde", False),
        ("clyde.webhook", False),
        ("loguru_discord.sink", False),
        ("clydesdale", True),
        (None, True),
    ],
)
def test_clyde_records_are_not_forwarded(name: str | None, forwarded: bool) -> None:  # noqa: FBT001
    assert logs.forwardable({"name": name}) is forwarded


def test_quiet_records_are_not_forwarded() -> None:
    assert logs.forwardable({"name": "takedown.runner", "extra": {}})
    assert not logs.forwardable({"name": "takedown.runner", "extra": {"quiet": True}})


@pytest.mark.parametrize(
    ("message", "redacted"),
    [
        (
            'http://127.0.0.1:80 "POST /api/webhooks/123/s3cr3t-T_k.n?wait=True"',
            'http://127.0.0.1:80 "POST /api/webhooks/<redacted>?wait=True"',
        ),
        (
            "Failed: https://discord.com/api/webhooks/123/s3cr3t/messages/4 (HTTP 500)",
            "Failed: https://discord.com/api/webhooks/<redacted>/messages/4 (HTTP 500)",
        ),
        (
            "GET https://api.github.com/repos/a/b",
            "GET https://api.github.com/repos/a/b",
        ),
    ],
)
def test_webhook_paths_are_redacted(message: str, redacted: str) -> None:
    record: dict[str, Any] = {"message": message}

    # A whole Loguru record is not needed: redact() only touches the message.
    logs.redact(record)  # ty: ignore[invalid-argument-type]

    assert record["message"] == redacted


@pytest.fixture
def real_logging() -> Iterator[None]:
    """Let ``configure_logging()`` change global logging, then undo it."""
    root: logging.Logger = logging.getLogger()
    handlers: list[logging.Handler] = root.handlers[:]
    level: int = root.level

    yield

    root.handlers[:] = handlers
    root.setLevel(level)
    logger.remove()
    logger.configure(patcher=lambda _record: None)

    for name in logs.HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)


@pytest.mark.usefixtures("real_logging")
def test_debug_logs_never_show_a_webhook_token(serve: Serve) -> None:
    server: LoopbackServer = serve(
        lambda _: Reply(
            body=b'{"id": "1"}', headers={"Content-Type": "application/json"}
        )
    )
    logs.configure_logging(LogSettings(level="DEBUG"))
    lines: list[str] = []
    logger.add(lines.append, level="TRACE")
    logging.getLogger("urllib3.connectionpool").debug(
        '%s "POST %s"', server.url, "/hooks/OTHERSHAPEDTOKEN"
    )
    logging.getLogger("clyde.webhook").debug("POST /api/webhooks/123456/CLYDETOKEN")

    delivery: Delivery = DiscordNotifier().send(
        f"{server.url}/api/webhooks/123456/SECRETTOKENVALUE",
        Message(
            notice=parse("2026/12/2026-12-03-acme.md"),
            url="https://github.com/github/dmca/blob/c1/2026/12/2026-12-03-acme.md",
            keywords=("acme",),
            detected_at=NOW,
            published_at=None,
        ),
    )

    assert delivery.outcome is Outcome.DELIVERED
    assert any("/api/webhooks/<redacted>" in line for line in lines)
    assert not any("TOKEN" in line for line in lines)
