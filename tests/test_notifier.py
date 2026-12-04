import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, Self

import msgspec
import pytest
from clyde.components import Container

from takedown.notice import Notice, NoticeKind, parse
from takedown.notifier import (
    COLORS,
    TEXT_BUDGET,
    DiscordNotifier,
    Message,
    Outcome,
    build,
    code,
    describe,
    escape,
    plain_url,
    truncate,
)
from tests.conftest import Exchange, LoopbackServer, Reply
from tests.samples import FORM, FREE_FORM

type Serve = Callable[[Callable[[Exchange], Reply]], LoopbackServer]

WEBHOOK: str = "https://discord.com/api/webhooks/1/secret-token-value"
DETECTED: datetime = datetime(2026, 12, 3, 22, tzinfo=UTC)
PUBLISHED: datetime = datetime(2026, 12, 3, 21, 45, tzinfo=UTC)


def message(notice: Notice | None = None, **changes: Any) -> Message:  # noqa: ANN401
    base = Message(
        notice=notice or parse("2026/12/2026-12-03-take-two-10.md", FORM),
        url="https://github.com/github/dmca/blob/c1/2026/12/2026-12-03-take-two-10.md",
        keywords=("take-two", "rockstar"),
        detected_at=DETECTED,
        published_at=PUBLISHED,
    )

    return replace(base, **changes)


def payload(webhook_url: str, msg: Message, *, minimal: bool = False) -> dict[str, Any]:
    return msgspec.json.decode(
        msgspec.json.encode(build(webhook_url, msg, minimal=minimal))
    )


def texts(data: dict[str, Any]) -> list[str]:
    container = data["components"][0]

    return [c["content"] for c in container["components"] if c["type"] == 10]


class TestLayout:
    def test_payload_shape(self: Self) -> None:
        data = payload(WEBHOOK, message())
        container, row = data["components"]

        # Clyde enforces Discord's component limits when decoding.
        msgspec.json.decode(msgspec.json.encode(container), type=Container)
        assert data["flags"] & (1 << 15), "Components V2"
        assert data["allowed_mentions"] == {"parse": []}
        assert "username" not in data
        assert container["accent_color"] == COLORS[NoticeKind.TAKEDOWN]
        assert [(b["label"], b["url"]) for b in row["components"]] == [
            (
                "View Notice on GitHub",
                "https://github.com/github/dmca/blob/c1/2026/12/2026-12-03-take-two-10.md",
            )
        ]

    def test_text(self: Self) -> None:
        heading, details, repositories, original, footer = texts(
            payload(WEBHOOK, message())
        )

        assert heading == "## Take Two DMCA Takedown Notice"
        assert details == (
            f"Received <t:{int(datetime(2026, 12, 3, 12, tzinfo=UTC).timestamp())}:D>"
            f" · Published <t:{int(PUBLISHED.timestamp())}:R>"
        )
        assert repositories == (
            "### Reported Repositories\n"
            "- [coyote/roadrunner-clone](https://github.com/coyote/roadrunner-clone)\n"
            "- [wile/roadrunner-clone](https://github.com/wile/roadrunner-clone)"
        )
        assert original == (
            "### Original Work\n"
            "- <https://acme.example/roadrunner>\n"
            "- <https://mirror.example/rr>"
        )
        assert (
            footer == "-# `2026-12-03-take-two-10.md` · Matched: `take-two`, `rockstar`"
        )

    def test_detected_when_publication_is_unknown(self: Self) -> None:
        details = texts(payload(WEBHOOK, message(published_at=None)))[1]

        assert f"Detected <t:{int(DETECTED.timestamp())}:R>" in details

    def test_free_form_mentions(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-globex-counternotice.md", FREE_FORM)
        data = payload(WEBHOOK, message(notice))
        text = "\n".join(texts(data))

        assert "### Repositories Mentioned" in text
        assert (
            data["components"][0]["accent_color"] == COLORS[NoticeKind.COUNTER_NOTICE]
        )
        assert text.startswith("## Globex DMCA Counter Notice\n")

    def test_minimal(self: Self) -> None:
        data = payload(WEBHOOK, message(), minimal=True)

        assert len(texts(data)) == 1
        assert (
            data["components"][1]["components"][0]["label"] == "View Notice on GitHub"
        )

    def test_every_repository_and_link_that_fits_is_listed(self: Self) -> None:
        notice = replace(
            parse("2026/12/2026-12-03-acme.md"),
            repositories=tuple(f"owner/repo-{i}" for i in range(25)),
            original_work=tuple(f"https://acme.example/{i}" for i in range(8)),
        )
        text = "\n".join(texts(payload(WEBHOOK, message(notice))))

        assert text.count("](https://github.com/owner/") == 25
        assert text.count("- <https://acme.example/") == 8
        assert "more…" not in text

    def test_long_lists_end_with_a_count(self: Self) -> None:
        notice = replace(
            parse("2026/12/2026-12-03-acme.md"),
            repositories=tuple(f"owner/repo-{i}" for i in range(2000)),
            original_work=tuple(f"https://acme.example/{i}" for i in range(50)),
        )
        sections = texts(payload(WEBHOOK, message(notice)))
        repositories, original = sections[2], sections[3]
        shown = repositories.count("](https://github.com/owner/")

        assert sum(len(s) for s in sections) <= TEXT_BUDGET
        assert shown > 10
        assert repositories.endswith(f"\n-# and {2000 - shown:,} more…")
        links = original.count("- <https://acme.example/")
        assert original.startswith("### Original Work\n")
        assert original.endswith(f"\n-# and {50 - links} more…")

    def test_links_fill_what_repositories_leave(self: Self) -> None:
        notice = replace(
            parse("2026/12/2026-12-03-acme.md"),
            repositories=tuple(f"owner/repo-{i}" for i in range(60)),
            original_work=tuple(f"https://acme.example/{i}" for i in range(500)),
        )
        sections = texts(payload(WEBHOOK, message(notice)))
        shown = sections[3].count("- <https://acme.example/")

        assert sum(len(s) for s in sections) <= TEXT_BUDGET
        assert sections[2].count("](https://github.com/owner/") == 60
        assert 0 < shown < 500
        assert sections[3].endswith(f"\n-# and {500 - shown} more…")

    def test_repository_links_are_not_escaped(self: Self) -> None:
        notice = replace(
            parse("2026/12/2026-12-03-acme.md"), repositories=("sal063/AC6_recomp",)
        )
        text = "\n".join(texts(payload(WEBHOOK, message(notice))))

        assert "- [sal063/AC6_recomp](https://github.com/sal063/AC6_recomp)" in text

    def test_filename_only_notice(self: Self) -> None:
        notice = parse("2020/10/2020-10-23-riaa-reversal.pdf")
        heading, details, footer = texts(payload(WEBHOOK, message(notice)))

        assert heading == "## Riaa DMCA Reversal"
        noon = int(datetime(2020, 10, 23, 12, tzinfo=UTC).timestamp())
        assert details.startswith(f"Received <t:{noon}:D> · ")
        assert footer.startswith("-# `2020-10-23-riaa-reversal.pdf` · Matched: `")


class TestHostileText:
    def hostile(self: Self) -> Notice:
        long_word = "x" * 5000
        return Notice(
            path="2026/12/2026-12-03-@everyone-[x](https:__evil).md",
            name="2026-12-03-@everyone-[x](https:__evil).md",
            kind=NoticeKind.TAKEDOWN,
            heading="# <@123> **[click](https://evil.example)** " + long_word,
            received=date(2026, 12, 3),
            form=True,
            ownership="line one\n# heading\n> quote <@&456> `code` ||spoiler|| "
            + long_word,
            repositories=tuple(f"o{i}/{'r' * 100}" for i in range(40)),
            original_work=tuple(f"https://e.example/`{'p' * 400}`" for i in range(5)),
        )

    def test_within_limits(self: Self) -> None:
        data = payload(WEBHOOK, message(self.hostile(), keywords=("k" * 500,)))

        assert sum(len(t) for t in texts(data)) <= TEXT_BUDGET
        msgspec.json.decode(msgspec.json.encode(data["components"][0]), type=Container)

    def test_markdown_is_escaped(self: Self) -> None:
        text = "\n".join(texts(payload(WEBHOOK, message(self.hostile()))))

        assert "<@" not in text.replace("\\<@", "")
        assert "[click]" not in text.replace("\\[click\\]", "")
        assert "\n# heading" not in text
        assert "](https://evil" not in text

    def test_helpers(self: Self) -> None:
        assert escape("a\n\n*b*_c_ <@1>") == "a \\*b\\*\\_c\\_ \\<@1\\>"
        assert truncate("abc  def", 5) == "abc…"
        assert truncate("abc", 5) == "abc"
        assert plain_url("https://a.example/x_y?q=1") == "<https://a.example/x_y?q=1>"
        assert plain_url("https://a.example/`x`") == "https://a.example/\\`x\\`"
        assert plain_url("javascript:alert(1)") == "javascript:alert\\(1\\)"
        assert plain_url("https://a.example/" + "p" * 300).endswith("p\u2026")
        assert code("a`b") == f"`a{chr(0x02CB)}b`"

    def test_keywords_are_code_and_capped(self: Self) -> None:
        keywords = ("a`b", *(f"keyword-{i}" for i in range(100)))
        footer = texts(payload(WEBHOOK, message(keywords=keywords)))[-1]
        shown = footer.count("`keyword-")

        assert footer.startswith(
            f"-# `2026-12-03-take-two-10.md` \u00b7 Matched: `a{chr(0x02CB)}b`, "
        )
        assert 0 < shown < 100
        assert footer.endswith(f"` and {100 - shown} more\u2026")


class TestDelivery:
    def route(self: Self, *statuses: int) -> Callable[[Exchange], Reply]:
        queue = list(statuses)

        def answer(_exchange: Exchange) -> Reply:
            status = queue.pop(0) if queue else 200
            body = (
                json.dumps({"retry_after": 0.01, "global": False}).encode()
                if status == 429
                else b'{"id": "1"}'
                if status == 200
                else json.dumps({"message": "nope", "code": 0}).encode()
            )

            return Reply(
                status=status, body=body, headers={"Content-Type": "application/json"}
            )

        return answer

    def send(self: Self, serve: Serve, *statuses: int) -> tuple[Any, LoopbackServer]:
        server = serve(self.route(*statuses))
        url = f"{server.url}/api/webhooks/1/secret-token-value"

        return DiscordNotifier().send(url, message()), server

    def test_delivered(self: Self, serve: Serve) -> None:
        delivery, server = self.send(serve, 200)

        assert delivery.outcome is Outcome.DELIVERED
        (exchange,) = server.exchanges
        assert "wait=True" in exchange.path
        assert "with_components=True" in exchange.path

    def test_rejected_message_falls_back_to_minimal(self: Self, serve: Serve) -> None:
        delivery, server = self.send(serve, 400, 200)

        assert delivery.outcome is Outcome.DELIVERED
        assert delivery.minimal
        full, minimal = (json.loads(e.body) for e in server.exchanges)
        assert len(minimal["components"][0]["components"]) == 1
        assert len(full["components"][0]["components"]) > 1

    @pytest.mark.parametrize(
        ("statuses", "outcome", "attempts"),
        [
            ((413, 400), Outcome.REJECTED, 2),
            ((401,), Outcome.UNUSABLE, 1),
            ((403,), Outcome.UNUSABLE, 1),
            ((404,), Outcome.UNUSABLE, 1),
            ((500,), Outcome.TRANSIENT, 1),
            ((503,), Outcome.TRANSIENT, 1),
            ((429,) * 6, Outcome.TRANSIENT, 6),
            ((429, 200), Outcome.DELIVERED, 2),
        ],
    )
    def test_failures_are_classified(
        self: Self,
        serve: Serve,
        statuses: tuple[int, ...],
        outcome: Outcome,
        attempts: int,
    ) -> None:
        delivery, server = self.send(serve, *statuses)

        assert delivery.outcome is outcome
        assert len(server.exchanges) == attempts
        assert "secret-token-value" not in (delivery.detail or "")

    def test_unreachable(self: Self) -> None:
        delivery = DiscordNotifier().send(
            "http://127.0.0.1:9/api/webhooks/1/secret-token-value", message()
        )

        assert delivery.outcome is Outcome.TRANSIENT
        assert "secret-token-value" not in (delivery.detail or "")

    def test_clyde_validation_error_is_a_rejection(
        self: Self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[bool] = []

        def execute(*_args: object, **_kwargs: object) -> None:
            calls.append(True)
            msg = "invalid component"
            raise ValueError(msg)

        monkeypatch.setattr("clyde.Webhook.execute", execute)

        delivery = DiscordNotifier().send(WEBHOOK, message())

        assert delivery.outcome is Outcome.REJECTED
        assert len(calls) == 2


def test_describe_redacts_the_token() -> None:
    error = ConnectionError(
        "Max retries exceeded with url: /api/webhooks/1/secret-token-value?wait=True"
    )

    assert describe(error, WEBHOOK) == (
        "ConnectionError: Max retries exceeded with url: <redacted>?wait=True"
    )
