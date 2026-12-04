import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
lazy from jsonschema.protocols import Validator

from takedown.config import SCHEMA_ID, json_schema, json_schema_text

ROOT: Path = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def validator() -> Validator:
    schema: dict[str, Any] = json_schema()
    Draft202012Validator.check_schema(schema)

    return Draft202012Validator(schema)


def test_committed_schema_is_current() -> None:
    committed: str = (ROOT / "config.schema.json").read_text(encoding="utf-8")

    assert committed == json_schema_text(), (
        "config.schema.json is stale; regenerate it with "
        "`uv run takedown --schema > config.schema.json`"
    )


def test_schema_identity() -> None:
    schema = json_schema()

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == SCHEMA_ID
    assert schema["additionalProperties"] is False


def test_example_declares_and_matches_the_schema(
    validator: Validator,
) -> None:
    text: str = (ROOT / "config.example.toml").read_text(encoding="utf-8")

    assert text.startswith(f"#:schema {SCHEMA_ID}\n")
    assert list(validator.iter_errors(tomllib.loads(text))) == []


INSTANCE: dict[str, Any] = {
    "webhook_urls": ["https://discord.com/api/webhooks/1/a"],
    "keywords": ["acme"],
}


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"instances": []},
        {"instances": [INSTANCE], "extra": 1},
        {"instances": [INSTANCE | {"name": "x"}]},
        {"instances": [INSTANCE | {"keywords": []}]},
        {"instances": [INSTANCE | {"keywords": [""]}]},
        {"instances": [INSTANCE | {"webhook_urls": []}]},
        {"instances": [INSTANCE | {"match_filename": False, "match_body": False}]},
        {"instances": [INSTANCE | {"whole_word": "yes"}]},
    ],
)
def test_invalid_documents_are_rejected(
    validator: Validator, document: dict[str, Any]
) -> None:
    assert not validator.is_valid(document), json.dumps(document)


def test_valid_document(validator: Validator) -> None:
    assert validator.is_valid({"instances": [INSTANCE | {"match_body": False}]})
