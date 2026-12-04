from datetime import datetime, timedelta
from typing import Self, override

import pytest
from loguru import logger

from takedown.database import Database, NoticeRecord, webhook_key
from takedown.errors import FetchError, StorageError
from takedown.notifier import Outcome
from takedown.runner import Runner, Summary, is_notice_path
from tests.conftest import (
    NOW,
    WEBHOOK_A,
    WEBHOOK_B,
    FakeGitHub,
    FakeNotifier,
    instance,
    settings,
)
from tests.samples import FORM
lazy from takedown.config import InstanceSettings
lazy from takedown.github import Head

EXISTING: dict[str, str] = {
    "2025/12/2025-12-01-old.md": "An old notice about acme.",
    "2026/11/2026-11-30-older.md": "Another old notice about acme.",
    "README.md": "Not a notice.",
    ".github/workflow.yml": "Not a notice either.",
}


class Clock:
    def __init__(self: Self) -> None:
        self.now: datetime = NOW

    def __call__(self: Self) -> datetime:
        return self.now


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub(EXISTING)


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def clock() -> Clock:
    return Clock()


def run(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    *instances: InstanceSettings,
) -> Summary:
    file = settings(*instances)

    return Runner(file, github, database, notifier, clock=clock).run()


def status(database: Database, path: str) -> str:
    (record,) = [r for r in database.pending() if r.path == path] or [None]

    if record is not None:
        return record.status

    with database.session() as session:
        found = session.get(NoticeRecord, path)
        assert found is not None

        return found.status


@pytest.fixture
def seeded(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    run(github, database, notifier, clock)
    github.calls.clear()
    github.requests = 0


def test_notice_paths() -> None:
    assert is_notice_path("2026/12/a.md")
    assert is_notice_path("2026/111/a.md")
    assert is_notice_path("206/10/a.md")
    assert is_notice_path("2011/a.markdown")
    assert not is_notice_path("README.md")
    assert not is_notice_path("2026")
    assert not is_notice_path("data/2026/a.md")


def test_first_run_seeds_silently(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    logs: list[tuple[str, str]],
) -> None:
    summary = run(github, database, notifier, clock)

    assert summary.seeded == 2
    assert notifier.sent == []
    assert github.calls == ["head", "walk /"]
    assert github.requests == 2
    assert set(database.known()) == {
        "2025/12/2025-12-01-old.md",
        "2026/11/2026-11-30-older.md",
    }
    assert set(database.trees()) == {"2025", "2026"}
    assert any(level == "WARNING" and "First run" in m for level, m in logs)


@pytest.mark.usefixtures("seeded")
def test_idle_run_makes_one_request(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    run(github, database, notifier, clock)

    assert github.calls == ["head"]
    assert github.requests == 1
    assert notifier.sent == []


@pytest.mark.usefixtures("seeded")
def test_new_notice_is_delivered(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    head = github.change({"2026/12/2026-12-03-take-two-10.md": FORM})
    root = github.head().tree_sha
    github.calls.clear()
    github.requests = 0

    summary = run(github, database, notifier, clock, instance(keywords=["roadrunner"]))

    assert (summary.new, summary.notified) == (1, 1)
    ((url, message),) = notifier.sent
    assert url == WEBHOOK_A
    assert message.keywords == ("roadrunner",)
    assert message.published_at == github.published
    assert message.detected_at == NOW
    assert message.url.endswith(f"/blob/{head}/2026/12/2026-12-03-take-two-10.md")
    assert message.notice.heading == "Take Two"
    assert github.calls == [
        "head",
        f"tree {root}",
        "walk 2026",
        "raw 2026/12/2026-12-03-take-two-10.md",
        "published 2026/12/2026-12-03-take-two-10.md",
    ]
    assert github.requests == 4, "head, root, one changed directory, publication"
    assert status(database, "2026/12/2026-12-03-take-two-10.md") == "notified"

    notifier.sent.clear()
    run(github, database, notifier, clock, instance(keywords=["roadrunner"]))

    assert notifier.sent == [], "nothing is sent twice"


@pytest.mark.usefixtures("seeded")
def test_instances_report_only_their_kinds(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change(
        {
            "2026/12/2026-12-03-acme.md": "About acme.",
            "2026/12/2026-12-03-acme-counternotice.md": "Disputing acme.",
        }
    )

    summary = run(
        github,
        database,
        notifier,
        clock,
        instance(webhook_urls=[WEBHOOK_A], counter_notices=False),
        instance(webhook_urls=[WEBHOOK_B], takedown_notices=False),
    )

    assert (summary.new, summary.notified) == (2, 2)
    assert sorted((url, m.notice.name) for url, m in notifier.sent) == [
        (WEBHOOK_A, "2026-12-03-acme.md"),
        (WEBHOOK_B, "2026-12-03-acme-counternotice.md"),
    ]


@pytest.mark.usefixtures("seeded")
def test_unmatched_notice_costs_no_lookup(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change({"2026/12/2026-12-03-globex.md": "About globex."})

    summary = run(github, database, notifier, clock)

    assert summary.unmatched == 1
    assert notifier.sent == []
    assert not any(c.startswith("published") for c in github.calls)
    assert status(database, "2026/12/2026-12-03-globex.md") == "unmatched"


@pytest.mark.usefixtures("seeded")
def test_rename_and_edit_are_not_reported(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change(
        {
            "2026/12/2025-12-01-old.md": EXISTING["2025/12/2025-12-01-old.md"],
            "2026/11/2026-11-30-older.md": "Edited notice about acme.",
        },
        remove=("2025/12/2025-12-01-old.md",),
    )

    summary = run(github, database, notifier, clock)

    assert (summary.duplicate, summary.edited, summary.new) == (1, 1, 0)
    assert notifier.sent == []
    assert status(database, "2026/12/2025-12-01-old.md") == "duplicate"
    assert (
        database.known()["2026/11/2026-11-30-older.md"]
        != EXISTING["2026/11/2026-11-30-older.md"]
    )


@pytest.mark.usefixtures("seeded")
def test_only_changed_directories_are_listed(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change(
        {
            "2027/01/2027-01-02-acme.md": "acme",
            "206/10/2026-10-02-acme.md": "acme again",
        }
    )

    summary = run(github, database, notifier, clock)

    assert summary.new == 2
    assert sorted(c for c in github.calls if c.startswith("walk")) == [
        "walk 2027",
        "walk 206",
    ]
    assert len(notifier.sent) == 2


@pytest.mark.usefixtures("seeded")
def test_mistyped_path_fixed_later_is_not_reported_twice(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change({"2026/111/2026-11-30-acme.md": "acme"})
    run(github, database, notifier, clock)
    github.change(
        {"2026/11/2026-11-30-acme.md": "acme"}, remove=("2026/111/2026-11-30-acme.md",)
    )

    summary = run(github, database, notifier, clock)

    assert summary.duplicate == 1
    assert len(notifier.sent) == 1


@pytest.mark.usefixtures("seeded")
def test_identical_text_published_again_is_reported(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    again: str = EXISTING["2025/12/2025-12-01-old.md"]
    github.change(
        {"2026/12/2026-12-03-acme.md": again, "2026/12/2026-12-03-acme-2.md": again}
    )

    summary: Summary = run(github, database, notifier, clock)

    assert (summary.new, summary.duplicate) == (2, 0)
    assert len(notifier.sent) == 2


@pytest.mark.usefixtures("seeded")
def test_a_rename_explains_one_new_path_only(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change({"2026/111/2026-11-30-acme.md": "acme"})
    run(github, database, notifier, clock)
    github.change(
        {"2026/11/2026-11-30-acme.md": "acme", "2026/12/2026-12-01-acme.md": "acme"},
        remove=("2026/111/2026-11-30-acme.md",),
    )

    moved: Summary = run(github, database, notifier, clock)

    assert (moved.duplicate, moved.new) == (1, 1)
    assert len(notifier.sent) == 2

    # The old path stays gone, but its rename is already accounted for.
    github.change({"2026/12/2026-12-03-acme.md": "acme"})

    later: Summary = run(github, database, notifier, clock)

    assert (later.duplicate, later.new) == (0, 1)
    assert len(notifier.sent) == 3


@pytest.mark.usefixtures("seeded")
def test_shared_webhook_receives_one_message(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change({"2026/12/2026-12-03-take-two-10.md": FORM})

    run(
        github,
        database,
        notifier,
        clock,
        instance(keywords=["take-two"], webhook_urls=[WEBHOOK_A]),
        instance(
            keywords=["roadrunner", "take-two"], webhook_urls=[WEBHOOK_A, WEBHOOK_B]
        ),
        instance(keywords=["roadrunner"], webhook_urls=[WEBHOOK_B], enabled=False),
    )

    assert notifier.urls() == [WEBHOOK_A, WEBHOOK_B]
    assert notifier.sent[0][1].keywords == ("take-two", "roadrunner")
    assert notifier.sent[1][1].keywords == ("roadrunner", "take-two")


@pytest.mark.usefixtures("seeded")
def test_partial_failure_is_retried_next_run(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    path = "2026/12/2026-12-03-acme.md"
    github.change({path: "acme"})
    notifier.outcomes[WEBHOOK_B] = [Outcome.TRANSIENT]
    both = instance(webhook_urls=[WEBHOOK_A, WEBHOOK_B])

    first = run(github, database, notifier, clock, both)

    assert first.pending == 1
    assert status(database, path) == "pending"
    assert database.deliveries(path) == {webhook_key(WEBHOOK_A)}

    notifier.sent.clear()
    github.calls.clear()
    second = run(github, database, notifier, clock, both)

    assert notifier.urls() == [WEBHOOK_B]
    assert second.notified == 1
    assert status(database, path) == "notified"
    assert "published " + path not in github.calls, "publication time was stored"


@pytest.mark.usefixtures("seeded")
def test_unusable_webhook_is_skipped_for_the_rest_of_the_run(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change(
        {"2026/12/2026-12-03-acme.md": "acme", "2026/12/2026-12-03-acme-2.md": "acme 2"}
    )
    notifier.outcomes[WEBHOOK_A] = [Outcome.UNUSABLE]

    summary = run(
        github, database, notifier, clock, instance(webhook_urls=[WEBHOOK_A, WEBHOOK_B])
    )

    assert notifier.urls() == [WEBHOOK_A, WEBHOOK_B, WEBHOOK_B]
    assert summary.pending == 2


@pytest.mark.usefixtures("seeded")
def test_rejected_message_fails_the_notice(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    path = "2026/12/2026-12-03-acme.md"
    github.change({path: "acme"})
    notifier.outcomes[WEBHOOK_A] = [Outcome.REJECTED]

    summary = run(github, database, notifier, clock)

    assert summary.failed == 1
    assert status(database, path) == "failed"


@pytest.mark.usefixtures("seeded")
def test_undelivered_notice_expires_after_a_week(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    path = "2026/12/2026-12-03-acme.md"
    github.change({path: "acme"})
    notifier.outcomes[WEBHOOK_A] = [Outcome.TRANSIENT] * 3

    run(github, database, notifier, clock)
    clock.now = NOW + timedelta(days=6)
    run(github, database, notifier, clock)

    assert status(database, path) == "pending"

    clock.now = NOW + timedelta(days=7)
    summary = run(github, database, notifier, clock)

    assert summary.expired == 1
    assert status(database, path) == "expired"


@pytest.mark.usefixtures("seeded")
def test_download_failure_keeps_the_notice_pending(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    path = "2026/12/2026-12-03-acme.md"
    github.change({path: "acme"})
    github.raw_failures.add(path)

    summary = run(github, database, notifier, clock)

    assert summary.pending == 1
    assert notifier.sent == []

    github.raw_failures.clear()
    summary = run(github, database, notifier, clock)

    assert summary.notified == 1


@pytest.mark.usefixtures("seeded")
def test_unknown_publication_time(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    github.change({"2026/12/2026-12-03-acme.md": "acme"})
    github.published = None

    run(github, database, notifier, clock)

    assert notifier.sent[0][1].published_at is None


@pytest.mark.usefixtures("seeded")
def test_pdf_is_matched_on_filename(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    path = "2026/12/2026-12-03-acme-court-order.pdf"
    github.change({path: "%PDF-1.7 binary"})

    run(github, database, notifier, clock)

    assert f"raw {path}" not in github.calls
    assert len(notifier.sent) == 1


def test_repository_mismatch(
    github: FakeGitHub, database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    database.checkpoint("example/other")

    with pytest.raises(StorageError):
        run(github, database, notifier, clock)


def test_github_refusal_aborts_the_run(
    database: Database, notifier: FakeNotifier, clock: Clock
) -> None:
    class Missing(FakeGitHub):
        @override
        def head(self: Self) -> Head:
            url: str = "https://api.github.com"

            raise FetchError(url, "HTTP 404", status=404)

    with pytest.raises(FetchError):
        run(Missing(), database, notifier, clock)


@pytest.mark.usefixtures("seeded")
def test_outage_is_reported_once_it_persists(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    logs: list[tuple[str, str]],
) -> None:
    quiet: list[bool] = []
    handler = logger.add(
        lambda m: quiet.append(m.record["extra"].get("quiet") is True),
        level="WARNING",
    )
    github.down = True

    try:
        summaries = [run(github, database, notifier, clock) for _ in range(4)]
        github.down = False
        github.change({"2026/12/2026-12-03-acme.md": "acme"})
        recovered = run(github, database, notifier, clock)
    finally:
        logger.remove(handler)

    assert all(s.unavailable for s in summaries)
    assert not recovered.unavailable
    assert recovered.notified == 1
    errors = [m for level, m in logs if level == "ERROR"]
    assert len(errors) == 1
    assert errors[0].startswith("GitHub has been unavailable for 3 runs in a row")
    assert ("WARNING", "GitHub is available again after 4 failed runs") in logs
    # Runs 1, 2, and 4 warn on the console only; the alert and recovery are sent.
    assert quiet == [True, True, False, True, False]
    assert database.clear_failures() == 0


@pytest.mark.usefixtures("seeded")
def test_short_outage_recovers_quietly(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    logs: list[tuple[str, str]],
) -> None:
    github.down = True
    run(github, database, notifier, clock)
    github.down = False
    run(github, database, notifier, clock)

    assert not [m for level, m in logs if level == "ERROR"]
    assert ("INFO", "GitHub is available again after 1 failed runs") in logs


@pytest.mark.usefixtures("seeded")
def test_outage_while_processing_stops_the_run(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = [f"2026/12/2026-12-03-acme-{i}.md" for i in range(3)]
    github.change({p: f"acme {p}" for p in paths})

    original = github.raw

    def raw(path: str, commit: str) -> str:
        if path != paths[0]:
            github.down = True

        return original(path, commit)

    monkeypatch.setattr(github, "raw", raw)
    summary = run(github, database, notifier, clock)

    assert summary.unavailable
    assert (summary.new, summary.notified, summary.pending) == (3, 1, 2)
    assert [c for c in github.calls if c.startswith("raw")] == [
        f"raw {paths[0]}",
        f"raw {paths[1]}",
    ], "no request is made after GitHub becomes unavailable"
    assert status(database, paths[1]) == "pending"
    assert status(database, paths[2]) == "pending"

    github.down = False
    monkeypatch.setattr(github, "raw", original)
    summary = run(github, database, notifier, clock)

    assert summary.notified == 2


@pytest.mark.usefixtures("seeded")
def test_api_outage_skips_publication_lookups(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = [f"2026/12/2026-12-03-acme-{i}.md" for i in range(3)]
    github.change({p: f"acme {p}" for p in paths})
    original = github.published_at

    def published_at(path: str, commit: str) -> datetime:
        github.down = True

        try:
            return original(path, commit)
        finally:
            github.down = False

    monkeypatch.setattr(github, "published_at", published_at)
    summary = run(github, database, notifier, clock)

    assert summary.notified == 3
    assert not summary.unavailable
    assert [m.published_at for _, m in notifier.sent] == [None, None, None]
    assert len([c for c in github.calls if c.startswith("published")]) == 1


def test_short_keywords_are_reported(
    github: FakeGitHub,
    database: Database,
    notifier: FakeNotifier,
    clock: Clock,
    logs: list[tuple[str, str]],
) -> None:
    run(github, database, notifier, clock, instance(keywords=["ea"]))

    assert any(level == "WARNING" and "instances[0]" in m for level, m in logs)
