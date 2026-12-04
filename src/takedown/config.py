"""Load Takedown's settings, each from exactly one place.

Runtime settings come from ``TAKEDOWN_*`` environment variables (or a ``.env``
file): the ``config.toml`` path, the database path, the DMCA repository, the
GitHub token, and logging.

What to look for and where to report it comes from ``config.toml``: a list of
instances, each with its own keywords, matching options, and webhooks. Instances
have no names; logs refer to them by index (``instances[0]``).

A setting is never read from both. Unknown environment variables are ignored;
unknown keys in ``config.toml`` are a configuration error.
"""

import json
import tomllib
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from takedown.errors import ConfigError
from takedown.notice import NoticeKind, normalize

DEFAULT_CONFIG_PATH: Path = Path("config.toml")

SCHEMA_ID: str = (
    "https://raw.githubusercontent.com/EthanC/Takedown/main/config.schema.json"
)
SCHEMA_DIALECT: str = "https://json-schema.org/draft/2020-12/schema"

type LogLevel = Literal[
    "TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"
]

type Keyword = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"\S")
]


class LogSettings(BaseModel):
    """Console logging and log forwarding to Discord."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    level: LogLevel = "INFO"
    discord_webhook_url: HttpUrl | None = None
    discord_level: LogLevel = "WARNING"

    @field_validator("level", "discord_level", mode="before")
    @classmethod
    def _uppercase(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


class DatabaseSettings(BaseModel):
    """SQLite persistence."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    path: Path = Path("takedown.db")


class GitHubSettings(BaseModel):
    """The DMCA repository and how to authenticate with GitHub."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    repository: Annotated[
        str, StringConstraints(pattern=r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
    ] = "github/dmca"
    """``owner/name`` of the repository to watch."""

    token: SecretStr | None = None
    """Optional token; raises the API limit from 60 to 5,000 requests per hour."""


class EnvironmentSettings(BaseSettings):
    """Runtime settings, read only from ``TAKEDOWN_*`` environment variables.

    Variable names join the setting's path with underscores, so ``log.level`` is
    ``TAKEDOWN_LOG_LEVEL``. Unknown variables are ignored, and a variable set to
    an empty string counts as unset.
    """

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_prefix="TAKEDOWN_",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
    )

    config: Path = DEFAULT_CONFIG_PATH
    """Location of ``config.toml``."""

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    github: GitHubSettings = Field(default_factory=GitHubSettings)
    log: LogSettings = Field(default_factory=LogSettings)

    @classmethod
    def load(cls) -> Self:
        """Read settings from the environment and ``.env``.

        Returns:
            The validated settings.

        Raises:
            ConfigError: An environment variable has an invalid value.
        """
        try:
            return cls()
        except ValidationError as e:
            msg: str = "Invalid environment variables:\n  " + "\n  ".join(
                _problems(e, prefix="TAKEDOWN_")
            )

            raise ConfigError(msg) from e


KIND_OPTIONS: tuple[str, ...] = (
    "takedown_notices",
    "counter_notices",
    "retractions",
    "reversals",
)
"""The instance options that choose which kinds of notice are reported."""


class InstanceSettings(BaseModel):
    """One ``[[instances]]`` table: what to look for and where to report it."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        title="Instance",
        json_schema_extra={
            "description": (
                "Keywords to look for in new notices, and the webhooks matching "
                "notices are posted to."
            ),
            "allOf": [
                {
                    "not": {
                        "description": (
                            "match_filename and match_body cannot both be false."
                        ),
                        "required": ["match_filename", "match_body"],
                        "properties": {
                            "match_filename": {"const": False},
                            "match_body": {"const": False},
                        },
                    }
                },
                {
                    "not": {
                        "description": (
                            "takedown_notices, counter_notices, retractions, and "
                            "reversals cannot all be false."
                        ),
                        "required": list(KIND_OPTIONS),
                        "properties": {name: {"const": False} for name in KIND_OPTIONS},
                    }
                },
            ],
        },
    )

    enabled: bool = Field(default=True, description="Whether this instance is checked.")
    webhook_urls: list[HttpUrl] = Field(
        min_length=1,
        description=(
            "Discord webhooks matching notices are posted to. A webhook shared "
            "with another instance receives each notice once."
        ),
    )
    keywords: list[Keyword] = Field(
        min_length=1,
        description="Words or phrases to look for, matched case-insensitively.",
    )
    require_all: bool = Field(
        default=False,
        description=(
            "Require every keyword to match (in the filename or the body) instead "
            "of any one."
        ),
    )
    match_filename: bool = Field(
        default=True,
        description=(
            "Look for keywords in the notice's filename, as written and with "
            "hyphens as spaces."
        ),
    )
    match_body: bool = Field(
        default=True,
        description=(
            "Look for keywords in the text the submitter wrote. GitHub's form "
            "questions and preambles are never matched."
        ),
    )
    whole_word: bool = Field(
        default=False,
        description=(
            'Match keywords only as whole words, so "ea" does not match "team".'
        ),
    )
    takedown_notices: bool = Field(default=True, description="Report takedown notices.")
    counter_notices: bool = Field(
        default=True,
        description="Report counter notices, which dispute a takedown notice.",
    )
    retractions: bool = Field(
        default=True,
        description="Report retractions, which withdraw an earlier notice.",
    )
    reversals: bool = Field(
        default=True,
        description="Report reversals, which undo an earlier notice.",
    )

    @field_validator("keywords")
    @classmethod
    def _keywords_have_text(cls, value: list[str]) -> list[str]:
        # Matching ignores "**", so a keyword made only of it would be empty and
        # match every notice.
        for keyword in value:
            if not normalize(keyword):
                msg: str = f"{keyword!r} has no text to look for"

                raise ValueError(msg)

        return value

    @field_validator("keywords")
    @classmethod
    def _dedupe_keywords(cls, value: list[str]) -> list[str]:
        return list({keyword.casefold(): keyword for keyword in value}.values())

    @field_validator("webhook_urls")
    @classmethod
    def _dedupe_webhooks(cls, value: list[HttpUrl]) -> list[HttpUrl]:
        return list({str(url): url for url in value}.values())

    @model_validator(mode="after")
    def _match_something(self: Self) -> Self:
        if not (self.match_filename or self.match_body):
            msg: str = "match_filename and match_body cannot both be false"

            raise ValueError(msg)

        return self

    @model_validator(mode="after")
    def _report_something(self: Self) -> Self:
        if not any(getattr(self, name) for name in KIND_OPTIONS):
            msg: str = (
                "takedown_notices, counter_notices, retractions, and reversals "
                "cannot all be false"
            )

            raise ValueError(msg)

        return self

    def reports(self: Self, kind: NoticeKind) -> bool:
        """Check whether this instance reports a kind of notice.

        Args:
            kind: The notice's kind.

        Returns:
            Whether the option for that kind is on.
        """
        match kind:
            case NoticeKind.TAKEDOWN:
                return self.takedown_notices
            case NoticeKind.COUNTER_NOTICE:
                return self.counter_notices
            case NoticeKind.RETRACTION:
                return self.retractions
            case NoticeKind.REVERSAL:
                return self.reversals


class FileSettings(BaseModel):
    """What to look for and where to report it, read only from ``config.toml``."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        title="Takedown configuration",
        json_schema_extra={
            "description": (
                "Instances that report matching GitHub DMCA notices to Discord."
            )
        },
    )

    instances: list[InstanceSettings] = Field(
        min_length=1,
        description=(
            "Each instance has its own keywords and webhooks. Instances have no "
            "names; logs refer to them by index, starting at 0."
        ),
    )

    @classmethod
    def load(cls, path: Path) -> Self:
        """Read settings from a TOML file.

        Args:
            path: Location of ``config.toml``.

        Returns:
            The validated settings.

        Raises:
            ConfigError: The file is missing, unreadable, or invalid. Every invalid
                setting is reported at once.
        """
        try:
            document: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as e:
            msg: str = (
                f"{path} does not exist; copy config.example.toml to {path} and "
                "edit it, or point TAKEDOWN_CONFIG at your configuration"
            )

            raise ConfigError(msg) from e
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            msg = f"Failed to read {path}: {e}"

            raise ConfigError(msg) from e

        problems: list[str] = [
            f"{key}: set with {_variable(key)}, not in config.toml"
            for key in document
            if key in EnvironmentSettings.model_fields
        ]
        document = {
            key: value
            for key, value in document.items()
            if key not in EnvironmentSettings.model_fields
        }

        try:
            settings: Self = cls.model_validate(document)
        except ValidationError as e:
            problems.extend(_problems(e))
        else:
            if not problems:
                return settings

        msg = f"Invalid configuration in {path}:\n  " + "\n  ".join(problems)

        raise ConfigError(msg)


def json_schema() -> dict[str, Any]:
    """Build the JSON Schema for ``config.toml`` from ``FileSettings``.

    Returns:
        A JSON Schema (draft 2020-12) document.
    """
    schema: dict[str, Any] = FileSettings.model_json_schema()

    return {"$schema": SCHEMA_DIALECT, "$id": SCHEMA_ID, **schema}


def json_schema_text() -> str:
    """Serialize the ``config.toml`` schema exactly as ``config.schema.json`` holds it.

    Returns:
        The schema as indented JSON with a trailing newline.
    """
    return json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n"


def _variable(field_name: str) -> str:
    """Name the environment variable (or variables) for an environment setting."""
    annotation: object = EnvironmentSettings.model_fields[field_name].annotation
    name: str = f"TAKEDOWN_{field_name.upper()}"

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return f"{name}_* environment variables"

    return f"the {name} environment variable"


def _problems(error: ValidationError, prefix: str = "") -> list[str]:
    """Describe each validation failure on one line, naming its location."""
    lines: list[str] = []

    for item in error.errors():
        if prefix:
            name: str = prefix + "_".join(str(part) for part in item["loc"]).upper()
        else:
            name = ""

            for part in item["loc"]:
                name += f"[{part}]" if isinstance(part, int) else f".{part}"

            name = name.removeprefix(".") or "(root)"

        lines.append(f"{name}: {item['msg']}")

    return lines
