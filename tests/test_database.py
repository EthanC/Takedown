import sqlite3
from datetime import UTC, datetime
lazy from pathlib import Path

import pytest

from takedown.database import (
    Database,
    NoticeRecord,
    NoticeStatus,
    webhook_key,
)
from takedown.errors import StorageError


def test_checkpoint_is_created_once(database: Database) -> None:
    first = database.checkpoint("github/dmca")
    again = database.checkpoint("GitHub/DMCA")

    assert first.repository == again.repository == "github/dmca"
    assert again.seeded_at is None


def test_repository_mismatch(database: Database) -> None:
    database.checkpoint("github/dmca")

    with pytest.raises(StorageError, match="created for github/dmca"):
        database.checkpoint("example/other")


def test_seed(database: Database) -> None:
    database.checkpoint("github/dmca")

    count = database.seed(
        "head1", {"2026": "t1"}, [("2026/01/a.md", "s1"), ("2026/01/b.md", "s2")]
    )

    assert count == 2
    assert database.known() == {"2026/01/a.md": "s1", "2026/01/b.md": "s2"}
    assert database.trees() == {"2026": "t1"}
    checkpoint = database.checkpoint("github/dmca")
    assert checkpoint.head_sha == "head1"
    assert checkpoint.seeded_at is not None
    assert checkpoint.seeded_at.tzinfo is UTC
    assert not database.has_pending()


def test_seed_is_atomic(database: Database) -> None:
    database.checkpoint("github/dmca")

    with pytest.raises(StorageError):
        database.seed("head1", {"2026": "t1"}, [("same.md", "a"), ("same.md", "b")])

    assert database.known() == {}
    assert database.trees() == {}
    assert database.checkpoint("github/dmca").seeded_at is None


def test_discovery_and_pending(database: Database) -> None:
    database.checkpoint("github/dmca")
    database.seed("head1", {"2026": "t1"}, [("2026/01/a.md", "s1")])
    later = datetime(2026, 12, 3, 12, tzinfo=UTC)
    earlier = datetime(2026, 12, 3, 11, tzinfo=UTC)

    database.record_discovery(
        "head2",
        {"2026": "t2", "2027": "t3"},
        [
            NoticeRecord(
                path="2027/01/z.md",
                sha="s9",
                status=NoticeStatus.PENDING,
                first_seen=later,
                commit_sha="head2",
            ),
            NoticeRecord(
                path="2026/02/b.md",
                sha="s3",
                status=NoticeStatus.PENDING,
                first_seen=earlier,
                commit_sha="head2",
            ),
            NoticeRecord(
                path="2026/02/c.md",
                sha="s1",
                status=NoticeStatus.DUPLICATE,
                first_seen=later,
                commit_sha="head2",
            ),
        ],
        {"2026/01/a.md": "s1-edited"},
    )

    assert database.trees() == {"2026": "t2", "2027": "t3"}
    assert database.known()["2026/01/a.md"] == "s1-edited"
    assert database.duplicates() == ["s1"]
    assert database.checkpoint("github/dmca").head_sha == "head2"
    pending = database.pending()
    assert [p.path for p in pending] == ["2026/02/b.md", "2027/01/z.md"]
    assert pending[0].first_seen == earlier, "time zone reattached"
    assert database.has_pending()


def test_deliveries(database: Database) -> None:
    key = webhook_key("https://discord.com/api/webhooks/1/secret")

    database.record_delivery("2026/01/a.md", key)
    database.record_delivery("2026/01/a.md", key)

    assert database.deliveries("2026/01/a.md") == {key}
    assert database.deliveries("2026/01/b.md") == set()
    assert "secret" not in key
    assert len(key) == 64


def test_database_survives_reopening(tmp_path: Path) -> None:
    path = tmp_path / "takedown.db"
    first = Database(path)
    first.checkpoint("github/dmca")
    first.seed("head1", {}, [("2026/01/a.md", "s1")])
    first.close()

    second = Database(path)

    assert second.known() == {"2026/01/a.md": "s1"}
    second.close()


def test_failures_are_counted(database: Database) -> None:
    database.checkpoint("github/dmca")

    assert database.clear_failures() == 0
    assert [database.record_failure() for _ in range(3)] == [1, 2, 3]
    assert database.clear_failures() == 3
    assert database.clear_failures() == 0


def test_database_from_before_failures_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "old.db"

    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE checkpoint (id INTEGER PRIMARY KEY, repository TEXT, "
            "head_sha TEXT, seeded_at DATETIME, updated_at DATETIME)"
        )
        connection.execute(
            "INSERT INTO checkpoint VALUES (1, 'github/dmca', 'abc', "
            "'2026-12-01 00:00:00', '2026-12-01 00:00:00')"
        )

    database = Database(path)

    try:
        assert database.checkpoint("github/dmca").head_sha == "abc"
        assert database.record_failure() == 1
    finally:
        database.close()


def test_unwritable_location(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("")

    with pytest.raises(StorageError):
        Database(blocker / "takedown.db")
