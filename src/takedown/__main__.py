"""Command-line entry point: ``takedown`` or ``python -m takedown``."""

import argparse
import sys

from loguru import logger

from takedown import PROJECT_URL, __version__
from takedown.config import (
    EnvironmentSettings,
    FileSettings,
    LogSettings,
    json_schema_text,
)
from takedown.database import Database
from takedown.errors import ConfigError, FetchError, StorageError, TakedownError
from takedown.github import GitHub
from takedown.logs import configure_logging
from takedown.notifier import DiscordNotifier
from takedown.runner import Runner, Summary

EXIT_OK: int = 0
EXIT_FAILURE: int = 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: Arguments, without the program name. ``None`` reads ``sys.argv``.

    Returns:
        The parsed arguments.
    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="takedown",
        description=(
            "Check GitHub's DMCA repository once for notices added since the last "
            "run and report those matching your keywords to Discord. Settings come "
            "from TAKEDOWN_* environment variables and config.toml."
        ),
    )
    parser.add_argument(
        "--schema",
        action="store_true",
        help="print the JSON Schema for config.toml and exit",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run Takedown once and return a process exit code.

    Args:
        argv: Arguments, without the program name. ``None`` reads ``sys.argv``.

    Returns:
        ``0`` when the run completed (failed deliveries are retried next run), or
        ``1`` when the run itself failed.
    """
    args: argparse.Namespace = parse_args(argv)

    if args.schema:
        sys.stdout.write(json_schema_text())

        return EXIT_OK

    try:
        environment: EnvironmentSettings = EnvironmentSettings.load()
    except ConfigError as e:
        configure_logging(LogSettings())
        logger.critical(str(e))

        return EXIT_FAILURE

    configure_logging(environment.log)

    try:
        summary: Summary = run(environment)
    except (ConfigError, StorageError, FetchError) as e:
        logger.critical(str(e))

        return EXIT_FAILURE
    except TakedownError as e:
        logger.opt(exception=e).critical(str(e))

        return EXIT_FAILURE
    except Exception as e:  # noqa: BLE001 - report the crash, then exit non-zero.
        logger.opt(exception=e).critical(f"Unexpected error: {e}")

        return EXIT_FAILURE
    finally:
        logger.complete()

    return EXIT_FAILURE if summary.unavailable else EXIT_OK


def run(environment: EnvironmentSettings) -> Summary:
    """Check the DMCA repository once.

    Args:
        environment: Runtime settings.

    Returns:
        Counts of what the run did.

    Raises:
        TakedownError: The run failed.
    """
    logger.info(f"Takedown {__version__}")
    logger.info(PROJECT_URL)

    settings: FileSettings = FileSettings.load(environment.config)
    token: str | None = (
        None
        if environment.github.token is None
        else environment.github.token.get_secret_value()
    )
    database: Database = Database(environment.database.path)

    try:
        with GitHub(environment.github.repository, token=token) as github:
            runner: Runner = Runner(settings, github, database, DiscordNotifier())
            summary: Summary = runner.run()
            outcome: str = f"{summary} ({github.requests} API requests)"

            if summary.unavailable:
                logger.info(f"Stopped early: {outcome}")
            else:
                logger.success(f"Finished: {outcome}")
    finally:
        database.close()

    return summary


if __name__ == "__main__":
    sys.exit(main())
