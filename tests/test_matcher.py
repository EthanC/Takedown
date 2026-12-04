from typing import Self

import pytest
from pydantic import ValidationError

from takedown.matcher import Matcher, short_keywords
from takedown.notice import Notice, parse
from tests.conftest import instance
from tests.samples import FORM


def matcher(**options: object) -> Matcher:
    return Matcher.from_settings(instance(**options))


ACME = parse("2026/12/2026-12-03-take-two-10.md", FORM)


class TestAnyAndAll:
    def test_any_keyword(self: Self) -> None:
        assert matcher(keywords=["globex", "roadrunner"]).match(ACME) == ("roadrunner",)

    def test_no_keyword(self: Self) -> None:
        assert matcher(keywords=["globex"]).match(ACME) == ()

    def test_require_all_needs_every_keyword(self: Self) -> None:
        assert (
            matcher(keywords=["globex", "roadrunner"], require_all=True).match(ACME)
            == ()
        )
        assert matcher(keywords=["take two", "roadrunner"], require_all=True).match(
            ACME
        ) == ("take two", "roadrunner")

    def test_require_all_combines_filename_and_body(self: Self) -> None:
        assert matcher(keywords=["take-two", "acme"], require_all=True).match(ACME) == (
            "take-two",
            "acme",
        )


class TestSwitches:
    def test_filename_as_written_and_with_spaces(self: Self) -> None:
        assert matcher(keywords=["take-two"]).match(ACME) == ("take-two",)
        assert matcher(keywords=["Take Two"]).match(ACME) == ("Take Two",)

    def test_filename_only(self: Self) -> None:
        only_name = matcher(keywords=["take-two", "acme"], match_body=False)

        assert only_name.match(ACME) == ("take-two",)

    def test_body_only(self: Self) -> None:
        only_body = matcher(keywords=["take-two", "acme"], match_filename=False)

        assert only_body.match(ACME) == ("acme",)


class TestText:
    def test_case_and_unicode_normalisation(self: Self) -> None:
        assert matcher(keywords=["ACME WIDGETS"]).match(ACME) == ("ACME WIDGETS",)
        assert matcher(keywords=["\uff21\uff23\uff2d\uff25"]).match(ACME) != ()

    def test_whole_word(self: Self) -> None:
        assert matcher(keywords=["widget"]).match(ACME) == ("widget",)
        assert matcher(keywords=["widget"], whole_word=True).match(ACME) == ()
        assert matcher(keywords=["widgets"], whole_word=True).match(ACME) == (
            "widgets",
        )

    def test_whole_word_allows_punctuation_inside_keyword(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-x.md", "We make c++ tools.")

        assert matcher(keywords=["c++"], whole_word=True).match(notice) == ("c++",)

    def test_text_in_angle_brackets_is_matched(self: Self) -> None:
        notice: Notice = parse(
            "2026/12/2026-12-03-x.md",
            "Example Corp <legal@globexgames.example> reports the repository at "
            "<https://github.com/someone/hooli-leak>.\n\n"
            "If size < 10 the initech check is skipped.\n\n> quoted",
        )

        for keyword in ("globex", "hooli", "initech"):
            assert matcher(keywords=[keyword]).match(notice) == (keyword,)

    def test_phrase_is_matched_across_html(self: Self) -> None:
        notice: Notice = parse(
            "2026/12/2026-12-03-x.md", "<b>Globex</b><br>Corporation"
        )

        assert matcher(keywords=["globex corporation"]).match(notice) != ()

    @pytest.mark.parametrize("keyword", ["**", "** **"])
    def test_keyword_without_text_is_rejected(self: Self, keyword: str) -> None:
        with pytest.raises(ValidationError, match="no text to look for"):
            matcher(keywords=[keyword])

    def test_markup_keyword_matches_only_itself(self: Self) -> None:
        tagged: Matcher = matcher(keywords=["<b>"])

        assert tagged.match(parse("2026/12/2026-12-03-x.md", "hello")) == ()
        assert tagged.match(parse("2026/12/2026-12-03-x.md", "<b>hello</b>")) != ()

    @pytest.mark.parametrize("keyword", ["npm", "perjury", "fair use", "fork"])
    def test_question_text_is_not_matched(self: Self, keyword: str) -> None:
        assert matcher(keywords=[keyword]).match(ACME) == ()


def test_short_keywords_warn_without_whole_word() -> None:
    assert list(short_keywords(instance(keywords=["ea", "acme"]))) == ["ea"]
    assert list(short_keywords(instance(keywords=["ea"], whole_word=True))) == []
