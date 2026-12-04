"""Run once: find new notices, match them, and deliver them."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Self, override
lazy from collections.abc import Callable, Mapping
lazy from datetime import datetime

from loguru import logger

from takedown.database import (
    NoticeRecord,
    NoticeStatus,
    utcnow,
    webhook_key,
)
from takedown.errors import FetchError, PayloadError
from takedown.matcher import Matcher, short_keywords
from takedown.notice import has_text, parse
from takedown.notifier import Delivery, Message, Outcome
lazy from takedown.config import FileSettings, InstanceSettings
lazy from takedown.database import Checkpoint, Database
lazy from takedown.github import Entry, GitHub, Head
lazy from takedown.notice import Notice
lazy from takedown.notifier import Notifier

# A notice not delivered to every matching webhook within this time is given up.
EXPIRY: timedelta = timedelta(days=7)
# Runs in a row that must find GitHub unavailable before it is reported as an
# error (and forwarded to Discord). Shorter outages are logged to the console.
ALERT_AFTER: int = 3


def is_notice_path(path: str) -> bool:
    """Decide whether a repository path holds a notice.

    Every file under an all-digit top-level directory counts, because notices
    are sometimes published under mistyped paths (``2026/111/``, ``206/10/``)
    and moved days later.

    Args:
        path: A path in the DMCA repository.

    Returns:
        Whether the path is below a notice directory.
    """
    top, _, rest = path.partition("/")

    return top.isdigit() and rest != ""


@dataclass(frozen=True, slots=True)
class Instance:
    """One configured instance, with its keywords compiled."""

    index: int
    settings: InstanceSettings
    matcher: Matcher

    @property
    def label(self: Self) -> str:
        """Name the instance in logs."""
        return f"instances[{self.index}]"


@dataclass(slots=True)
class Target:
    """A webhook a notice is delivered to, and why."""

    url: str
    label: str
    """Where the webhook is configured, for logs; never its URL."""
    keywords: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Summary:
    """Counts of what one run did."""

    seeded: int = 0
    new: int = 0
    duplicate: int = 0
    edited: int = 0
    notified: int = 0
    unmatched: int = 0
    pending: int = 0
    failed: int = 0
    expired: int = 0
    unavailable: bool = False
    """GitHub was down, unreachable, or rate limiting, so the run stopped early."""

    @override
    def __str__(self: Self) -> str:
        """Describe the run in one line."""
        if self.seeded:
            return f"recorded {self.seeded:,} existing notices"

        if replace(self, unavailable=False) == Summary():
            return "nothing new"

        return (
            f"{self.new} new, {self.notified} notified, {self.unmatched} unmatched, "
            f"{self.pending} pending, {self.failed} failed, {self.expired} expired, "
            f"{self.duplicate} renamed, {self.edited} edited"
        )


class Runner:
    """Check the DMCA repository once and report matching notices."""

    def __init__(
        self: Self,
        settings: FileSettings,
        github: GitHub,
        database: Database,
        notifier: Notifier,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        """Create a runner.

        Args:
            settings: The instances to match notices against.
            github: Client for the DMCA repository.
            database: Where progress is stored.
            notifier: Delivers notices to webhooks.
            clock: Returns the current time.
        """
        self.github: GitHub = github
        self.database: Database = database
        self.notifier: Notifier = notifier
        self.clock: Callable[[], datetime] = clock
        self.instances: list[Instance] = []
        self.summary: Summary = Summary()
        self._unusable: set[str] = set()
        self._api_unavailable: bool = False

        for index, instance in enumerate(settings.instances):
            item: Instance = Instance(
                index=index, settings=instance, matcher=Matcher.from_settings(instance)
            )

            if not instance.enabled:
                logger.info(f"Skipping {item.label}, it is disabled")

                continue

            if short := short_keywords(instance):
                logger.warning(
                    f"{item.label}: keywords shorter than 3 characters match inside "
                    f"other words ({', '.join(map(repr, short))}); consider "
                    "whole_word = true"
                )

            self.instances.append(item)

        if not self.instances:
            logger.warning("Every instance is disabled, no notice will be reported")

    def run(self: Self) -> Summary:
        """Discover new notices and deliver the pending ones.

        Returns:
            Counts of what the run did.

        When GitHub is down, unreachable, or rate limiting, the run stops early
        and sets ``Summary.unavailable``; what it had not done is left for the
        next run.

        Raises:
            StorageError: The database failed or belongs to another repository.
            FetchError: GitHub refused a request for another reason, such as a
                missing repository or an invalid token.
            PayloadError: GitHub returned something unexpected while discovering.
        """
        checkpoint: Checkpoint = self.database.checkpoint(self.github.repository)

        try:
            self._run(checkpoint)
        except FetchError as e:
            if not e.unavailable:
                raise

            self._unavailable(e)
        else:
            self._available()

        return self.summary

    def _run(self: Self, checkpoint: Checkpoint) -> None:
        """Seed, or discover and process."""
        head: Head = self.github.head()

        if checkpoint.seeded_at is None:
            self._seed(head)

            return

        if head.sha != checkpoint.head_sha:
            self._discover(head)
        elif not self.database.has_pending():
            logger.info(f"No new commits in {self.github.repository} since last run")

            return

        self._process(head)

    def _unavailable(self: Self, error: FetchError) -> None:
        """Count a run that found GitHub unavailable; report it once it persists."""
        self.summary.unavailable = True
        failures: int = self.database.record_failure()

        if failures == ALERT_AFTER:
            logger.error(
                f"GitHub has been unavailable for {failures} runs in a row; "
                f"Takedown will report when it is back: {error}"
            )
        else:
            logger.bind(quiet=True).warning(
                f"GitHub is unavailable, leaving the rest for the next run "
                f"(failed runs in a row: {failures}, reported at {ALERT_AFTER}): "
                f"{error}"
            )

    def _available(self: Self) -> None:
        """Reset the count of failed runs, reporting a recovery that was alerted."""
        failures: int = self.database.clear_failures()

        if failures >= ALERT_AFTER:
            logger.warning(f"GitHub is available again after {failures} failed runs")
        elif failures:
            logger.info(f"GitHub is available again after {failures} failed runs")

    def _seed(self: Self, head: Head) -> None:
        """Record every existing notice, so that only later ones are reported."""
        entries: list[Entry] = self.github.walk(head.tree_sha)
        trees: dict[str, str] = {
            e.path: e.sha for e in entries if e.kind == "tree" and e.path.isdigit()
        }
        files: list[tuple[str, str]] = [
            (e.path, e.sha)
            for e in entries
            if e.kind == "blob" and is_notice_path(e.path)
        ]

        self.summary.seeded = self.database.seed(head.sha, trees, files)

        logger.warning(
            f"First run: recorded {self.summary.seeded:,} existing notices in "
            f"{self.github.repository} without reporting them. Seeing this again "
            "means the database is not being kept between runs"
        )

    def _discover(self: Self, head: Head) -> None:
        """Find notices added, renamed, or edited since the last discovered head."""
        stored: dict[str, str] = self.database.trees()
        current: dict[str, str] = {
            e.path: e.sha
            for e in self.github.tree(head.tree_sha)
            if e.kind == "tree" and e.path.isdigit()
        }
        changed: list[str] = sorted(n for n, s in current.items() if stored.get(n) != s)
        known: dict[str, str] = self.database.known()
        listings: dict[str, list[Entry]] = {
            name: sorted(
                (e for e in self.github.walk(current[name], name) if e.kind == "blob"),
                key=lambda e: e.path,
            )
            for name in changed
        }
        moved: Counter[str] = self._moved(known, current, listings)
        new: list[NoticeRecord] = []
        edited: dict[str, str] = {}
        now: datetime = self.clock()

        for files in listings.values():
            for entry in files:
                previous: str | None = known.get(entry.path)

                if previous is not None:
                    if previous != entry.sha:
                        edited[entry.path] = entry.sha
                        self.summary.edited += 1
                        logger.info(f"Notice {entry.path} was edited, not reporting it")

                    continue

                if moved[entry.sha] > 0:
                    moved[entry.sha] -= 1
                    status: NoticeStatus = NoticeStatus.DUPLICATE
                    self.summary.duplicate += 1
                    logger.info(
                        f"Notice {entry.path} was published before under another "
                        "path, not reporting it"
                    )
                else:
                    status = NoticeStatus.PENDING
                    self.summary.new += 1
                    logger.info(f"Found new notice {entry.path}")

                new.append(
                    NoticeRecord(
                        path=entry.path,
                        sha=entry.sha,
                        status=status,
                        first_seen=now,
                        commit_sha=head.sha,
                    )
                )

        self.database.record_discovery(head.sha, current, new, edited)

    def _moved(
        self: Self,
        known: Mapping[str, str],
        current: Mapping[str, str],
        listings: Mapping[str, list[Entry]],
    ) -> Counter[str]:
        """Count, by blob SHA, the notices that left their path for a new one.

        A new path with known contents is a rename only when a path that held
        those contents is gone: its top-level directory was removed, or was
        listed in this run without it. Each gone path explains one rename, and
        the renames recorded in earlier runs are taken off the count. Identical
        text published again while the earlier notice still exists is a new
        notice.

        Args:
            known: Blob SHA of every path seen before this run.
            current: Tree SHA of each top-level notice directory at the head.
            listings: The files of each directory listed in this run.

        Returns:
            How many new paths each blob SHA can still account for as renames.
        """
        present: set[str] = {e.path for files in listings.values() for e in files}
        gone: Counter[str] = Counter()

        for path, sha in known.items():
            top: str = path.partition("/")[0]

            if top not in current or (top in listings and path not in present):
                gone[sha] += 1

        return gone - Counter(self.database.duplicates())

    def _process(self: Self, head: Head) -> None:
        """Match and deliver every pending notice.

        Raises:
            FetchError: GitHub became unavailable; the notices not yet processed
                stay pending.
        """
        pending: list[NoticeRecord] = self.database.pending()

        for position, record in enumerate(pending):
            try:
                status: NoticeStatus = self._process_one(
                    record, record.commit_sha or head.sha
                )
            except FetchError:
                self.summary.pending += len(pending) - position

                raise

            match status:
                case NoticeStatus.NOTIFIED:
                    self.summary.notified += 1
                case NoticeStatus.UNMATCHED:
                    self.summary.unmatched += 1
                case NoticeStatus.FAILED:
                    self.summary.failed += 1
                case NoticeStatus.EXPIRED:
                    self.summary.expired += 1
                case _:
                    self.summary.pending += 1

    def _process_one(self: Self, record: NoticeRecord, commit: str) -> NoticeStatus:
        """Match one pending notice and deliver it to every matching webhook."""
        try:
            body: str | None = (
                self.github.raw(record.path, commit) if has_text(record.path) else None
            )
        except (FetchError, PayloadError) as e:
            if isinstance(e, FetchError) and e.unavailable:
                raise

            logger.warning(f"Failed to download notice {record.path}: {e}")

            return self._postpone(record, str(e))

        notice: Notice = parse(record.path, body)
        targets: dict[str, Target] = self._targets(notice)

        if not targets:
            logger.info(f"Notice {record.path} matched no instance")

            return self._finish(record, NoticeStatus.UNMATCHED)

        if record.published_at is None and not self._api_unavailable:
            self._look_up_publication(record, commit)

        delivered: set[str] = self.database.deliveries(record.path)
        message: Message = Message(
            notice=notice,
            url=self.github.notice_url(record.path, commit),
            keywords=(),
            detected_at=record.first_seen,
            published_at=record.published_at,
        )
        results: list[Delivery] = [
            self._deliver(
                record.path, target, replace(message, keywords=tuple(target.keywords))
            )
            for target in targets.values()
            if webhook_key(target.url) not in delivered
        ]
        undelivered: list[Delivery] = [
            r for r in results if r.outcome in {Outcome.TRANSIENT, Outcome.UNUSABLE}
        ]
        rejected: list[Delivery] = [r for r in results if r.outcome is Outcome.REJECTED]

        if undelivered:
            return self._postpone(record, str(undelivered[0].detail))

        if rejected:
            return self._finish(
                record,
                NoticeStatus.FAILED,
                f"Discord rejected the message: {rejected[0].detail}",
            )

        return self._finish(record, NoticeStatus.NOTIFIED)

    def _deliver(self: Self, path: str, target: Target, message: Message) -> Delivery:
        """Send a notice to one webhook, record it if delivered, and log the result."""
        key: str = webhook_key(target.url)
        subject: str = f"notice {path} to {target.label}"

        if key in self._unusable:
            return Delivery(Outcome.UNUSABLE, detail="The webhook failed earlier")

        delivery: Delivery = self.notifier.send(target.url, message)

        match delivery.outcome:
            case Outcome.DELIVERED if delivery.minimal:
                self.database.record_delivery(path, key)
                logger.warning(
                    f"Delivered {subject} without details, Discord rejected the "
                    f"full message: {delivery.detail}"
                )
            case Outcome.DELIVERED:
                self.database.record_delivery(path, key)
                logger.success(f"Delivered {subject}")
            case Outcome.REJECTED:
                logger.error(
                    f"Failed to deliver {subject}, Discord rejected the message even "
                    f"without details: {delivery.detail}"
                )
            case Outcome.UNUSABLE:
                self._unusable.add(key)
                logger.error(
                    f"Failed to deliver {subject}, the webhook is invalid or was "
                    f"deleted ({delivery.detail}); skipping it for the rest of this "
                    "run, its notices stay pending"
                )
            case Outcome.TRANSIENT:
                logger.error(
                    f"Failed to deliver {subject} ({delivery.detail}); will retry "
                    "next run"
                )

        return delivery

    def _targets(self: Self, notice: Notice) -> dict[str, Target]:
        """Find the webhooks a notice goes to, each once, with its keywords."""
        targets: dict[str, Target] = {}

        for instance in self.instances:
            if not instance.settings.reports(notice.kind):
                continue

            if not (keywords := instance.matcher.match(notice)):
                continue

            logger.info(
                f"Notice {notice.path} matched {instance.label}: {', '.join(keywords)}"
            )

            for position, url in enumerate(instance.settings.webhook_urls):
                target: Target = targets.setdefault(
                    str(url),
                    Target(
                        url=str(url),
                        label=f"{instance.label}.webhook_urls[{position}]",
                    ),
                )
                target.keywords.extend(k for k in keywords if k not in target.keywords)

        return targets

    def _look_up_publication(self: Self, record: NoticeRecord, commit: str) -> None:
        """Store when a notice was published, if GitHub can say.

        A notice whose publication time is unknown is still delivered, showing
        when Takedown detected it instead. Once the API is unavailable, no more
        lookups are made this run.
        """
        try:
            record.published_at = self.github.published_at(record.path, commit)
        except FetchError as e:
            if not e.unavailable:
                logger.warning(
                    f"Failed to look up when {record.path} was published: {e}"
                )

                return

            self._api_unavailable = True
            logger.bind(quiet=True).warning(
                "The GitHub API is unavailable, so notices delivered in this run "
                f"show when they were detected instead of published: {e}"
            )
        except PayloadError as e:
            logger.warning(f"Failed to look up when {record.path} was published: {e}")
        else:
            self.database.save(record)

    def _postpone(self: Self, record: NoticeRecord, error: str) -> NoticeStatus:
        """Leave a notice pending for the next run, or give up after ``EXPIRY``."""
        if self.clock() - record.first_seen >= EXPIRY:
            logger.error(
                f"Giving up on notice {record.path}, it was found "
                f"{EXPIRY.days} days ago and is still undelivered: {error}"
            )

            return self._finish(record, NoticeStatus.EXPIRED, error)

        record.error = error
        self.database.save(record)

        return NoticeStatus.PENDING

    def _finish(
        self: Self, record: NoticeRecord, status: NoticeStatus, error: str | None = None
    ) -> NoticeStatus:
        record.status = status
        record.error = error
        self.database.save(record)

        return status
