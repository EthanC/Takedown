from pathlib import Path

import pytest

from takedown import __main__ as cli
from takedown.config import json_schema_text
from takedown.errors import FetchError, PayloadError, StorageError
from takedown.runner import Summary

ROOT: Path = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep configure_logging from replacing pytest's logging setup."""
    monkeypatch.setattr(cli, "configure_logging", lambda _settings: None)


def test_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--schema"]) == 0
    assert capsys.readouterr().out == json_schema_text()


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])

    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("takedown ")


def test_invalid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAKEDOWN_LOG_LEVEL", "loud")

    assert cli.main([]) == 1


def test_missing_config(tmp_path: Path) -> None:
    assert cli.main([]) == 1
    assert not (tmp_path / "takedown.db").exists(), "nothing is created"


def test_storage_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "config.toml").write_text(
        (ROOT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("TAKEDOWN_DATABASE_PATH", str(tmp_path / "file" / "x.db"))

    assert cli.main([]) == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (None, 0),
        (Summary(unavailable=True), 1),
        (FetchError("https://api.github.com", "HTTP 404", status=404), 1),
        (StorageError("disk full"), 1),
        (PayloadError("unexpected"), 1),
        (RuntimeError("bug"), 1),
    ],
)
def test_exit_codes(
    monkeypatch: pytest.MonkeyPatch, error: Exception | Summary | None, code: int
) -> None:
    def run(_environment: object) -> Summary:
        if isinstance(error, Exception):
            raise error

        return error or Summary()

    monkeypatch.setattr(cli, "run", run)

    assert cli.main([]) == code
