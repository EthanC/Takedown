from pathlib import Path
from typing import Self

import pytest

from takedown.config import EnvironmentSettings, FileSettings
from takedown.errors import ConfigError
from takedown.notice import NoticeKind
from tests.conftest import instance

VALID: str = """
[[instances]]
webhook_urls = ["https://discord.com/api/webhooks/1/a"]
keywords = ["acme"]
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")

    return path


class TestEnvironment:
    def test_defaults(self: Self) -> None:
        settings = EnvironmentSettings.load()

        assert settings.config == Path("config.toml")
        assert settings.database.path == Path("takedown.db")
        assert settings.github.repository == "github/dmca"
        assert settings.github.token is None
        assert settings.log.level == "INFO"
        assert settings.log.discord_webhook_url is None
        assert settings.log.discord_level == "WARNING"

    def test_every_variable(self: Self, monkeypatch: pytest.MonkeyPatch) -> None:
        variables: dict[str, str] = {
            "TAKEDOWN_CONFIG": "/data/config.toml",
            "TAKEDOWN_DATABASE_PATH": "/data/takedown.db",
            "TAKEDOWN_GITHUB_REPOSITORY": "example/notices",
            "TAKEDOWN_GITHUB_TOKEN": "ghp_secret",
            "TAKEDOWN_LOG_LEVEL": "debug",
            "TAKEDOWN_LOG_DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/2/x",
            "TAKEDOWN_LOG_DISCORD_LEVEL": "error",
        }

        for key, value in variables.items():
            monkeypatch.setenv(key, value)

        settings = EnvironmentSettings.load()

        assert settings.config == Path("/data/config.toml")
        assert settings.database.path == Path("/data/takedown.db")
        assert settings.github.repository == "example/notices"
        assert settings.github.token is not None
        assert settings.github.token.get_secret_value() == "ghp_secret"
        assert "ghp_secret" not in repr(settings)
        assert (settings.log.level, settings.log.discord_level) == ("DEBUG", "ERROR")
        assert str(settings.log.discord_webhook_url).endswith("/2/x")

    def test_empty_variables_count_as_unset(
        self: Self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in (
            "TAKEDOWN_CONFIG",
            "TAKEDOWN_DATABASE_PATH",
            "TAKEDOWN_GITHUB_TOKEN",
            "TAKEDOWN_LOG_LEVEL",
            "TAKEDOWN_LOG_DISCORD_WEBHOOK_URL",
        ):
            monkeypatch.setenv(name, "")

        assert EnvironmentSettings.load() == EnvironmentSettings()
        assert EnvironmentSettings.load().github.token is None
        assert EnvironmentSettings.load().database.path == Path("takedown.db")

    def test_dotenv_and_unknown_variables(self: Self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text(
            "TAKEDOWN_LOG_LEVEL=trace\nTAKEDOWN_NOT_AN_OPTION=1\n"
            "TAKEDOWN_INSTANCES=1\n",
            encoding="utf-8",
        )

        assert EnvironmentSettings.load().log.level == "TRACE"

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("TAKEDOWN_LOG_LEVEL", "loud"),
            ("TAKEDOWN_GITHUB_REPOSITORY", "not a repository"),
            ("TAKEDOWN_LOG_DISCORD_WEBHOOK_URL", "nope"),
        ],
    )
    def test_invalid_values_name_the_variable(
        self: Self, monkeypatch: pytest.MonkeyPatch, name: str, value: str
    ) -> None:
        monkeypatch.setenv(name, value)

        with pytest.raises(ConfigError, match=name):
            EnvironmentSettings.load()


class TestFile:
    def test_defaults(self: Self, tmp_path: Path) -> None:
        settings = FileSettings.load(write(tmp_path, VALID))
        (only,) = settings.instances

        assert only.enabled
        assert not only.require_all
        assert only.match_filename
        assert only.match_body
        assert not only.whole_word
        assert all(only.reports(kind) for kind in NoticeKind)

    def test_kinds(self: Self) -> None:
        only_counters = instance(takedown_notices=False, retractions=False)

        assert not only_counters.reports(NoticeKind.TAKEDOWN)
        assert only_counters.reports(NoticeKind.COUNTER_NOTICE)
        assert not only_counters.reports(NoticeKind.RETRACTION)
        assert only_counters.reports(NoticeKind.REVERSAL)

    def test_duplicates_are_dropped(self: Self, tmp_path: Path) -> None:
        settings = FileSettings.load(
            write(
                tmp_path,
                """
                [[instances]]
                webhook_urls = ["https://discord.com/api/webhooks/1/a",
                                "https://discord.com/api/webhooks/1/a"]
                keywords = [" Acme ", "acme", "globex"]
                """,
            )
        )

        assert settings.instances[0].keywords == ["acme", "globex"]
        assert len(settings.instances[0].webhook_urls) == 1

    def test_missing_file(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="does not exist"):
            FileSettings.load(tmp_path / "absent.toml")

    def test_malformed_toml(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="Failed to read"):
            FileSettings.load(write(tmp_path, "instances = ["))

    def test_unknown_keys_are_rejected(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError) as info:
            FileSettings.load(
                write(tmp_path, VALID + 'name = "x"\n[[instances]]\nkeyword = "a"\n')
            )

        message = str(info.value)
        assert "name: Extra inputs are not permitted" in message
        assert "instances[1].keyword: Extra inputs are not permitted" in message

    def test_environment_settings_are_rejected(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError) as info:
            FileSettings.load(write(tmp_path, VALID + '[log]\nlevel = "DEBUG"\n'))

        assert "log: set with TAKEDOWN_LOG_* environment variables" in str(info.value)

    def test_every_problem_is_reported_by_index(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError) as info:
            FileSettings.load(
                write(
                    tmp_path,
                    VALID
                    + """
                    [[instances]]
                    webhook_urls = []
                    keywords = [""]

                    [[instances]]
                    webhook_urls = ["not a url"]
                    keywords = ["a"]

                    [[instances]]
                    webhook_urls = ["https://discord.com/api/webhooks/3/c"]
                    keywords = ["a"]
                    match_filename = false
                    match_body = false

                    [[instances]]
                    webhook_urls = ["https://discord.com/api/webhooks/4/d"]
                    keywords = ["a"]
                    takedown_notices = false
                    counter_notices = false
                    retractions = false
                    reversals = false
                    """,
                )
            )

        message = str(info.value)
        assert "instances[0]" not in message
        assert "instances[1].webhook_urls: List should have at least 1 item" in message
        assert "instances[1].keywords[0]: String should have at least 1" in message
        assert "instances[2].webhook_urls[0]: Input should be a valid URL" in message
        assert "instances[3]: Value error, match_filename and match_body" in message
        assert "instances[4]: Value error, takedown_notices, counter_notices" in message

    def test_keyword_without_text_is_rejected(self: Self, tmp_path: Path) -> None:
        text: str = VALID.replace('"acme"', '"acme", "**"')

        with pytest.raises(ConfigError, match=r"instances\[0\]\.keywords: .*'\*\*'"):
            FileSettings.load(write(tmp_path, text))

    def test_no_instances(self: Self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="instances: Field required"):
            FileSettings.load(write(tmp_path, ""))
