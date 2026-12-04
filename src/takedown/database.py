"""SQLite persistence: what Takedown has seen and what it has delivered."""

import hashlib
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum, auto
from typing import ClassVar, Self, override
lazy from collections.abc import Generator, Iterable, Mapping, Sequence
lazy from pathlib import Path

from loguru import logger
from sqlalchemy import DateTime, Engine, TypeDecorator, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Field, Session, SQLModel, col, create_engine, delete, select
lazy from sqlalchemy import Dialect

from takedown.errors import StorageError


def utcnow() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(UTC)


def webhook_key(url: str) -> str:
    """Identify a webhook without storing its token.

    Args:
        url: The webhook's URL.

    Returns:
        The SHA-256 of the URL, in hexadecimal.
    """
    return hashlib.sha256(url.encode()).hexdigest()


class UTCDateTime(TypeDecorator[datetime]):
    """A datetime stored in UTC; SQLite drops the time zone, so it is reattached."""

    impl = DateTime
    cache_ok = True

    @override
    def process_bind_param(
        self: Self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None

        return value.astimezone(UTC).replace(tzinfo=None)

    @override
    def process_result_value(
        self: Self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None

        return value.replace(tzinfo=UTC)


class NoticeStatus(StrEnum):
    """Where a notice stands."""

    SEEDED = auto()
    """Already published when the database was created; never reported."""
    DUPLICATE = auto()
    """A notice published again under another path; never reported."""
    PENDING = auto()
    """New, and not yet delivered to every matching webhook."""
    UNMATCHED = auto()
    """New, but no instance's keywords matched."""
    NOTIFIED = auto()
    """Delivered to every matching webhook."""
    FAILED = auto()
    """Discord rejected the message, even in its minimal form."""
    EXPIRED = auto()
    """Still undelivered a week after it was found."""


class Checkpoint(SQLModel, table=True):
    """How far Takedown has read the repository. There is only one row."""

    __tablename__: ClassVar[str] = "checkpoint"

    id: int = Field(default=1, primary_key=True)
    repository: str
    head_sha: str | None = None
    seeded_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    updated_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    failures: int = 0
    """Runs in a row that found GitHub unavailable."""


class TreeRecord(SQLModel, table=True):
    """The SHA of a top-level directory at the last discovered head."""

    __tablename__: ClassVar[str] = "trees"

    name: str = Field(primary_key=True)
    sha: str


class NoticeRecord(SQLModel, table=True):
    """A notice file Takedown has seen."""

    __tablename__: ClassVar[str] = "notices"

    path: str = Field(primary_key=True)
    sha: str = Field(index=True)
    status: str = Field(index=True)
    first_seen: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)
    commit_sha: str | None = None
    """The head commit at which the notice was discovered."""
    published_at: datetime | None = Field(default=None, sa_type=UTCDateTime)
    error: str | None = None


class DeliveryRecord(SQLModel, table=True):
    """A notice delivered to one webhook."""

    __tablename__: ClassVar[str] = "deliveries"

    path: str = Field(primary_key=True)
    webhook: str = Field(primary_key=True)
    """``webhook_key()`` of the webhook URL."""
    delivered_at: datetime = Field(default_factory=utcnow, sa_type=UTCDateTime)


class Database:
    """Read and write Takedown's SQLite database.

    Every SQLAlchemy failure is raised as a ``StorageError``.
    """

    def __init__(self: Self, path: Path) -> None:
        """Open (and if necessary create) the database at ``path``.

        Args:
            path: Location of the SQLite database file.

        Raises:
            StorageError: The database could not be created or opened.
        """
        self.path: Path = path

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            msg: str = f"Failed to create the directory for database {path}: {e}"

            raise StorageError(msg) from e

        self._engine: Engine = create_engine(f"sqlite:///{path}")

        try:
            SQLModel.metadata.create_all(self._engine)
            self._migrate()
        except SQLAlchemyError as e:
            msg = (
                f"Failed to open database {path} (check that this user can write "
                f"to {path.parent}): {e.__cause__ or e}"
            )

            raise StorageError(msg) from e

        logger.debug(f"Opened database {path}")

    def _migrate(self: Self) -> None:
        """Add columns that ``create_all()`` does not add to existing tables."""
        columns: set[str] = {
            column["name"] for column in inspect(self._engine).get_columns("checkpoint")
        }

        if "failures" not in columns:
            with self._engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE checkpoint "
                        "ADD COLUMN failures INTEGER NOT NULL DEFAULT 0"
                    )
                )

            logger.info(f"Added the failures column to database {self.path}")

    def close(self: Self) -> None:
        """Dispose of pooled connections."""
        self._engine.dispose()

    @contextmanager
    def session(self: Self) -> Generator[Session]:
        """Open a session that commits on success and rolls back on failure.

        Yields:
            A SQLModel session.

        Raises:
            StorageError: A database operation failed.
        """
        try:
            with Session(self._engine, expire_on_commit=False) as session:
                yield session
                session.commit()
        except SQLAlchemyError as e:
            msg: str = f"Database operation failed: {e}"

            raise StorageError(msg) from e

    def checkpoint(self: Self, repository: str) -> Checkpoint:
        """Return the checkpoint, creating it for a new database.

        Args:
            repository: ``owner/name`` of the repository being watched.

        Returns:
            The checkpoint.

        Raises:
            StorageError: The database was created for another repository.
        """
        with self.session() as session:
            checkpoint: Checkpoint | None = session.get(Checkpoint, 1)

            if checkpoint is None:
                checkpoint = Checkpoint(repository=repository)
                session.add(checkpoint)
            elif checkpoint.repository.lower() != repository.lower():
                msg: str = (
                    f"Database {self.path} was created for {checkpoint.repository}, "
                    f"not {repository}; use another TAKEDOWN_DATABASE_PATH"
                )

                raise StorageError(msg)

            return checkpoint

    def seed(
        self: Self,
        head_sha: str,
        trees: Mapping[str, str],
        files: Iterable[tuple[str, str]],
    ) -> int:
        """Record every existing notice as seen, in one transaction.

        Args:
            head_sha: The head commit the listing was taken at.
            trees: SHA of each top-level notice directory.
            files: Path and blob SHA of every existing notice.

        Returns:
            How many notices were recorded.
        """
        now: datetime = utcnow()
        count: int = 0

        with self.session() as session:
            session.exec(delete(NoticeRecord))
            session.exec(delete(TreeRecord))

            for path, sha in files:
                session.add(
                    NoticeRecord(
                        path=path,
                        sha=sha,
                        status=NoticeStatus.SEEDED,
                        first_seen=now,
                    )
                )
                count += 1

            session.add_all(TreeRecord(name=n, sha=s) for n, s in trees.items())
            self._advance(session, head_sha, seeded_at=now)

        return count

    def trees(self: Self) -> dict[str, str]:
        """Return the stored SHA of each top-level directory.

        Returns:
            Directory name to tree SHA.
        """
        with self.session() as session:
            return {t.name: t.sha for t in session.exec(select(TreeRecord))}

    def known(self: Self) -> dict[str, str]:
        """Return every notice path Takedown has seen.

        Returns:
            Path to blob SHA.
        """
        with self.session() as session:
            rows: Sequence[tuple[str, str]] = session.exec(
                select(NoticeRecord.path, NoticeRecord.sha)
            ).all()

            return dict(rows)

    def duplicates(self: Self) -> list[str]:
        """Return the blob SHA of every notice recorded as a rename.

        Returns:
            One SHA per ``duplicate`` notice, so a SHA may repeat.
        """
        with self.session() as session:
            return list(
                session.exec(
                    select(NoticeRecord.sha).where(
                        NoticeRecord.status == NoticeStatus.DUPLICATE
                    )
                )
            )

    def record_discovery(
        self: Self,
        head_sha: str,
        trees: Mapping[str, str],
        new: Iterable[NoticeRecord],
        edited: Mapping[str, str],
    ) -> None:
        """Store what one discovery found, in one transaction.

        Args:
            head_sha: The head commit discovered.
            trees: SHA of each top-level notice directory at that commit.
            new: Notices seen for the first time.
            edited: New blob SHA of each known notice that changed.
        """
        with self.session() as session:
            session.add_all(new)

            for path, sha in edited.items():
                if (record := session.get(NoticeRecord, path)) is not None:
                    record.sha = sha
                    session.add(record)

            session.exec(delete(TreeRecord))
            session.add_all(TreeRecord(name=n, sha=s) for n, s in trees.items())
            self._advance(session, head_sha)

    def pending(self: Self) -> list[NoticeRecord]:
        """Return the notices waiting to be processed, oldest first.

        Returns:
            Pending notices.
        """
        with self.session() as session:
            return list(
                session.exec(
                    select(NoticeRecord)
                    .where(NoticeRecord.status == NoticeStatus.PENDING)
                    .order_by(col(NoticeRecord.first_seen), col(NoticeRecord.path))
                )
            )

    def has_pending(self: Self) -> bool:
        """Check whether any notice is waiting to be processed.

        Returns:
            Whether a pending notice exists.
        """
        with self.session() as session:
            return (
                session.exec(
                    select(NoticeRecord.path)
                    .where(NoticeRecord.status == NoticeStatus.PENDING)
                    .limit(1)
                ).first()
                is not None
            )

    def save(self: Self, record: NoticeRecord) -> None:
        """Store a notice's status, publication time, and error.

        Args:
            record: The notice.
        """
        with self.session() as session:
            session.merge(record)

    def deliveries(self: Self, path: str) -> set[str]:
        """Return the webhooks a notice was delivered to.

        Args:
            path: The notice's path.

        Returns:
            ``webhook_key()`` of each webhook.
        """
        with self.session() as session:
            return set(
                session.exec(
                    select(DeliveryRecord.webhook).where(DeliveryRecord.path == path)
                )
            )

    def record_delivery(self: Self, path: str, webhook: str) -> None:
        """Record that a notice was delivered to a webhook.

        Args:
            path: The notice's path.
            webhook: ``webhook_key()`` of the webhook.
        """
        with self.session() as session:
            session.merge(DeliveryRecord(path=path, webhook=webhook))

    def record_failure(self: Self) -> int:
        """Count a run that found GitHub unavailable.

        Returns:
            Runs in a row that found GitHub unavailable, this one included.
        """
        with self.session() as session:
            checkpoint: Checkpoint = self._checkpoint(session)
            checkpoint.failures += 1
            session.add(checkpoint)

            return checkpoint.failures

    def clear_failures(self: Self) -> int:
        """Reset the count of runs that found GitHub unavailable.

        Returns:
            The count before it was reset.
        """
        with self.session() as session:
            checkpoint: Checkpoint = self._checkpoint(session)
            failures: int = checkpoint.failures

            if failures:
                checkpoint.failures = 0
                session.add(checkpoint)

            return failures

    @staticmethod
    def _checkpoint(session: Session) -> Checkpoint:
        """Load the checkpoint inside a session."""
        checkpoint: Checkpoint | None = session.get(Checkpoint, 1)

        if checkpoint is None:
            msg: str = "The checkpoint is missing"

            raise StorageError(msg)

        return checkpoint

    @staticmethod
    def _advance(
        session: Session, head_sha: str, *, seeded_at: datetime | None = None
    ) -> None:
        """Move the checkpoint to a new head commit."""
        checkpoint: Checkpoint = Database._checkpoint(session)
        checkpoint.head_sha = head_sha
        checkpoint.updated_at = utcnow()

        if seeded_at is not None:
            checkpoint.seeded_at = seeded_at

        session.add(checkpoint)
