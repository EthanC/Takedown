"""Post notices to Discord webhooks as Components V2 messages."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time
from enum import StrEnum, auto
from typing import Protocol, Self
from urllib.parse import urlsplit
lazy from collections.abc import Sequence
lazy from datetime import date

import niquests
from clyde import (
    AllowedMentions,
    Markdown,
    RateLimitExceeded,
    RequestPolicy,
    Timestamp,
    Webhook,
)
from clyde.components import ActionRow, Container, LinkButton, TextDisplay
lazy from clyde.components.container import ContainerComponent

from takedown.notice import NoticeKind
lazy from takedown.notice import Notice

REQUEST_POLICY: RequestPolicy = RequestPolicy(
    connect_timeout=10.0,
    read_timeout=30.0,
    max_rate_limit_retries=5,
    total_timeout=120.0,
)

COLORS: dict[NoticeKind, int] = {
    NoticeKind.TAKEDOWN: 0xD22D39,
    NoticeKind.COUNTER_NOTICE: 0x5865F2,
    NoticeKind.RETRACTION: 0x99AAB5,
    NoticeKind.REVERSAL: 0x43A25A,
}

# Discord allows 4,000 characters across a message's text displays. Notice text
# is untrusted, so the message is kept comfortably below that.
TEXT_BUDGET: int = 3800
HEADING_LIMIT: int = 100
URL_LIMIT: int = 200
KEYWORDS_LIMIT: int = 300
KEYWORD_LIMIT: int = 100
ORIGINAL_WORK: str = Markdown.header_3("Original Work")

_KEYWORD_SEPARATOR: str = ", "
# MODIFIER LETTER GRAVE ACCENT, which looks like a backtick but ends no code span.
_BACKTICK_STANDIN: str = chr(0x02CB)
_ESCAPED: re.Pattern[str] = re.compile(r"([\\*_~`|<>#\[\]()])")
# URLs safe to show as links: no whitespace, brackets, quotes, or backticks.
_PLAIN_URL: re.Pattern[str] = re.compile(r"https?://[^\s<>\[\]()`'\"|\\]+")
_WHITESPACE: re.Pattern[str] = re.compile(r"\s+")


class Outcome(StrEnum):
    """What happened to one message."""

    DELIVERED = auto()
    REJECTED = auto()
    """Discord refused the message itself (HTTP 400 or 413, or Clyde rejected it)."""
    UNUSABLE = auto()
    """The webhook is wrong or gone (HTTP 401, 403, or 404)."""
    TRANSIENT = auto()
    """Discord could not be reached, failed, or kept rate limiting; try later."""


@dataclass(frozen=True, slots=True)
class Delivery:
    """The result of sending a notice to one webhook."""

    outcome: Outcome
    detail: str | None = None
    minimal: bool = False
    """Whether only the minimal message was delivered, after the full one was
    rejected."""


@dataclass(frozen=True, slots=True)
class Message:
    """Everything a notification shows."""

    notice: Notice
    url: str
    """Where the notice is shown on GitHub."""
    keywords: tuple[str, ...]
    """The keywords that matched."""
    detected_at: datetime
    published_at: datetime | None = None


class Notifier(Protocol):
    """Something that can deliver a notice to a webhook."""

    def send(self: Self, webhook_url: str, message: Message) -> Delivery:
        """Deliver a notice.

        Args:
            webhook_url: The webhook to post to.
            message: What to post.

        Returns:
            What happened.
        """
        ...


class DiscordNotifier:
    """Post notices to Discord webhooks."""

    def send(self: Self, webhook_url: str, message: Message) -> Delivery:
        """Post a notice, falling back to a minimal message if Discord rejects it.

        Args:
            webhook_url: The webhook to post to.
            message: What to post.

        Returns:
            What happened. Network errors are reported, never raised.
        """
        delivery: Delivery = self._execute(build(webhook_url, message), webhook_url)

        if delivery.outcome is not Outcome.REJECTED:
            return delivery

        fallback: Delivery = self._execute(
            build(webhook_url, message, minimal=True), webhook_url
        )

        if fallback.outcome is Outcome.DELIVERED:
            return Delivery(Outcome.DELIVERED, detail=delivery.detail, minimal=True)

        return fallback

    @staticmethod
    def _execute(webhook: Webhook, webhook_url: str) -> Delivery:
        outcome: Outcome
        error: Exception

        try:
            webhook.execute(request_policy=REQUEST_POLICY)
        except ValueError as e:
            outcome, error = Outcome.REJECTED, e
        except RateLimitExceeded as e:
            outcome, error = Outcome.TRANSIENT, e
        except niquests.HTTPError as e:
            outcome, error = _classify(_status(e)), e
        except niquests.RequestException as e:
            outcome, error = Outcome.TRANSIENT, e
        else:
            return Delivery(Outcome.DELIVERED)

        return Delivery(outcome, detail=describe(error, webhook_url))


def build(webhook_url: str, message: Message, *, minimal: bool = False) -> Webhook:
    """Build the webhook message for a notice without sending it.

    Args:
        webhook_url: The webhook to post to.
        message: What to post.
        minimal: Show only the heading and the button. Used when Discord rejects
            the full message.

    Returns:
        The webhook message.
    """
    webhook: Webhook = Webhook(url=webhook_url)

    webhook.set_wait(True)
    webhook.set_allowed_mentions(AllowedMentions(parse=[]))
    webhook.add_component(build_container(message, minimal=minimal))
    webhook.add_component(
        ActionRow(
            components=[LinkButton(label="View Notice on GitHub", url=message.url)]
        )
    )

    return webhook


def build_container(message: Message, *, minimal: bool = False) -> Container:
    """Lay out a notice as a Components V2 container.

    Args:
        message: What to post.
        minimal: Show only the heading.

    Returns:
        A container holding the notification's text.
    """
    notice: Notice = message.notice
    heading: str = Markdown.header_2(
        f"{escape(truncate(notice.heading, HEADING_LIMIT))} DMCA {notice.kind.label}"
    )
    components: list[ContainerComponent] = [TextDisplay(content=heading)]

    if not minimal:
        sections: list[str] = _sections(message, TEXT_BUDGET - len(heading))
        components.extend(TextDisplay(content=s) for s in sections)

    return Container(components=components).set_accent_color(COLORS[notice.kind])


def _sections(message: Message, budget: int) -> list[str]:
    """Write the body sections, listing as many repositories and links as fit."""
    notice: Notice = message.notice
    details: list[str] = []

    if notice.received is not None:
        details.append(f"Received {_received(notice.received)}")

    if message.published_at is not None:
        details.append(f"Published {Timestamp.relative_time(message.published_at)}")
    else:
        details.append(f"Detected {Timestamp.relative_time(message.detected_at)}")

    head: str = " · ".join(details)
    footer: str = Markdown.subtext(
        f"{code(notice.name)} · Matched: {_keywords(message.keywords)}"
    )
    available: int = budget - len(head) - len(footer)

    if available < 0:
        return [footer]

    title: str = Markdown.header_3(
        "Reported Repositories"
        if notice.repositories_reported
        else "Repositories Mentioned"
    )
    # Discord shows backslash escapes in link text literally. Repositories hold
    # only letters, digits, ".", "_", and "-" (see notice.repositories_in), so
    # they are safe to show unescaped.
    repositories: str | None = _fit(
        title,
        [
            Markdown.masked_link(repo, f"https://github.com/{repo}")
            for repo in notice.repositories
        ],
        # Repositories matter more, so they are fitted first, leaving room
        # only for the original work heading and its count.
        available - _section_length(ORIGINAL_WORK, 0, len(notice.original_work)),
    )

    if repositories is not None:
        available -= len(repositories)

    original: str | None = _fit(
        ORIGINAL_WORK, [plain_url(url) for url in notice.original_work], available
    )

    return [head, *(s for s in (repositories, original) if s is not None), footer]


def _keywords(keywords: Sequence[str]) -> str:
    """Show each matched keyword as inline code, as many as fit."""
    shown: list[str] = []
    length: int = 0

    for keyword in keywords:
        item: str = code(truncate(keyword, KEYWORD_LIMIT))
        length += len(item) + len(_KEYWORD_SEPARATOR)

        if shown and length > KEYWORDS_LIMIT:
            break

        shown.append(item)

    text: str = _KEYWORD_SEPARATOR.join(shown)

    if (hidden := len(keywords) - len(shown)) > 0:
        text += f" and {hidden:,} more…"

    return text


def _fit(title: str, items: list[str], available: int) -> str | None:
    """List as many items under a heading as fit, noting how many more there are.

    Args:
        title: The section's heading line.
        items: The list items, in order.
        available: The most characters the section may use.

    Returns:
        The section, or None when there are no items or not even the heading
        fits.
    """
    if not items:
        return None

    shown: int | None = None
    used: int = 0

    for count in range(len(items) + 1):
        if count > 0:
            used += len(Markdown.bulleted_list([items[count - 1]])) + 1

        if _section_length(title, used, len(items) - count) > available:
            break

        shown = count

    if shown is None:
        return None

    lines: list[str] = [title]

    if shown > 0:
        lines.append(Markdown.bulleted_list(items[:shown]))

    if (hidden := len(items) - shown) > 0:
        lines.append(_more(hidden))

    return "\n".join(lines)


def _section_length(title: str, items_length: int, hidden: int) -> int:
    """Measure a section whose shown list lines total ``items_length``.

    Args:
        title: The section's heading line.
        items_length: Length of the shown list lines, each with its newline.
        hidden: How many items are not shown.

    Returns:
        The section's length in characters; 0 for a section with no items.
    """
    if items_length == 0 and hidden == 0:
        return 0

    return len(title) + items_length + (len(_more(hidden)) + 1 if hidden else 0)


def _more(hidden: int) -> str:
    """Note how many items a list leaves out."""
    return Markdown.subtext(f"and {hidden:,} more…")


def code(text: str) -> str:
    """Show text as inline code, which renders no Markdown, links, or mentions.

    Args:
        text: The text to show.

    Returns:
        The text in an inline code span. Backticks, which would end the span,
        are replaced with a look-alike.
    """
    return Markdown.inline_code(text.replace("`", _BACKTICK_STANDIN) or " ")


def escape(text: str) -> str:
    """Show untrusted text literally: one line, no Markdown, no mentions.

    Args:
        text: The text to escape.

    Returns:
        The text on one line with Markdown characters escaped.
    """
    return _ESCAPED.sub(r"\\\1", _WHITESPACE.sub(" ", text).strip())


def truncate(text: str, limit: int) -> str:
    """Collapse whitespace and shorten text to at most ``limit`` characters.

    Args:
        text: The text to shorten.
        limit: The maximum length.

    Returns:
        The shortened text, ending in an ellipsis when it was cut.
    """
    text = _WHITESPACE.sub(" ", text).strip()

    if len(text) <= limit:
        return text

    return text[: limit - 1].rstrip() + "…"


def plain_url(url: str) -> str:
    """Show an untrusted URL as itself: clickable, but never under other text.

    Args:
        url: The URL to show.

    Returns:
        The URL in angle brackets, which Discord shows as the bare URL. A URL
        that is too long, or not a plain http(s) URL, is shown as escaped text.
    """
    if len(url) <= URL_LIMIT and _PLAIN_URL.fullmatch(url) is not None:
        return f"<{url}>"

    return escape(truncate(url, URL_LIMIT))


def _received(value: date) -> str:
    """Show a date as a Discord long-date timestamp, in the reader's time zone.

    Noon UTC is used so that every time zone from UTC-12 to UTC+11 shows the
    same calendar date.
    """
    return Timestamp.long_date(datetime.combine(value, time(12), tzinfo=UTC))


def _classify(status: int | None) -> Outcome:
    """Decide what an HTTP error status means for a delivery."""
    if status in {400, 413}:
        return Outcome.REJECTED

    if status in {401, 403, 404}:
        return Outcome.UNUSABLE

    return Outcome.TRANSIENT


def _status(error: niquests.HTTPError) -> int | None:
    response: niquests.Response | None = error.response

    return None if response is None else response.status_code


def describe(error: Exception, webhook_url: str) -> str:
    """Summarize a delivery error on one line, without the webhook's token.

    Args:
        error: The error.
        webhook_url: The webhook the error came from.

    Returns:
        The error's type and first line, with the token redacted.
    """
    text: str = str(error).strip()
    line: str = text.splitlines()[0] if text else ""
    # Transport errors quote the request's path, which ends with the token.
    for secret in (webhook_url, urlsplit(webhook_url).path.rstrip("/")):
        if secret.strip("/"):
            line = line.replace(secret, "<redacted>")

    return f"{type(error).__name__}: {line}" if line else type(error).__name__
