"""Configure Loguru sinks for the console and, optionally, Discord."""

import logging
import re
import sys
lazy from collections.abc import Mapping

from loguru import logger
from loguru_discord import DiscordSink, Intercept
lazy from loguru import Record

lazy from takedown.config import LogSettings

# Records from these packages never reach the Discord sink: a failing webhook
# would otherwise report its own failure to Discord, again and again.
DISCORD_EXCLUDED: tuple[str, ...] = ("clyde", "loguru_discord")

# Loggers that warn about every retry. Takedown reports a request only once its
# retries are used up, so these are demoted to debug. niquests' urllib3-future is
# importable as urllib3_future when the original urllib3 is also installed.
RETRY_LOGGERS: tuple[str, ...] = tuple(
    f"{package}.{module}"
    for package in ("urllib3", "urllib3_future")
    for module in ("connectionpool", "_async.connectionpool")
)

# The HTTP stack logs the path of every request, redirect, and retry at debug
# level, and a webhook's path ends with its token. Takedown logs its own GitHub
# requests, so these packages are only heard from info level up.
HTTP_LOGGERS: tuple[str, ...] = ("urllib3", "urllib3_future")

# The ID and token in a Discord webhook's path, wherever it is quoted.
_WEBHOOK_PATH: re.Pattern[str] = re.compile(
    r"(/webhooks/)[^/\s?#\"'<>]+/[^/\s?#\"'<>]+", re.IGNORECASE
)
REDACTED: str = "<redacted>"


def redact(record: Record) -> None:
    """Remove Discord webhook IDs and tokens from a record's message.

    Installed as Loguru's patcher, so it covers every record on its way to any
    sink, whichever library logged it.

    Args:
        record: The Loguru record, changed in place.
    """
    record["message"] = _WEBHOOK_PATH.sub(rf"\1{REDACTED}", record["message"])


def _demote_retry_warning(record: logging.LogRecord) -> bool:
    """Log urllib3's per-attempt retry warnings at debug level."""
    if record.levelno == logging.WARNING and str(record.msg).startswith("Retrying ("):
        record.levelno = logging.DEBUG
        record.levelname = logging.getLevelName(logging.DEBUG)

    return True


def forwardable(record: Mapping[str, object]) -> bool:
    """Decide whether a record may be forwarded to Discord.

    Args:
        record: The Loguru record.

    Returns:
        ``False`` for records logged by Clyde or Loguru-Discord themselves, and
        for records bound with ``quiet=True`` (``logger.bind(quiet=True)``),
        which are meant for the console only.
    """
    extra: object = record.get("extra")

    if isinstance(extra, Mapping) and extra.get("quiet") is True:
        return False

    name: object = record.get("name")

    if not isinstance(name, str):
        return True

    return not any(
        name == package or name.startswith(f"{package}.")
        for package in DISCORD_EXCLUDED
    )


def configure_logging(settings: LogSettings) -> None:
    """Replace Loguru's default sink with Takedown's configured sinks.

    Standard-library logging (used by Clyde, niquests, and SQLAlchemy) is routed
    through Loguru so every record shares one format and one set of destinations.
    No record carries a webhook's token: the HTTP stack's debug records are
    dropped, and ``redact`` cleans every message.

    Args:
        settings: Logging settings.
    """
    for name in RETRY_LOGGERS:
        retry_logger: logging.Logger = logging.getLogger(name)

        if _demote_retry_warning not in retry_logger.filters:
            retry_logger.addFilter(_demote_retry_warning)

    for name in HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)

    Intercept.setup()

    logger.configure(patcher=redact)
    logger.remove()
    logger.add(sys.stderr, level=settings.level, backtrace=False, diagnose=False)

    if settings.discord_webhook_url is None:
        logger.debug("Log forwarding to Discord is disabled")

        return

    logger.add(
        DiscordSink(str(settings.discord_webhook_url)),
        level=settings.discord_level,
        filter=forwardable,
        backtrace=False,
        diagnose=False,
        enqueue=True,
    )

    logger.debug(f"Forwarding {settings.discord_level} and above logs to Discord")
