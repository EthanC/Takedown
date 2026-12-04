from datetime import date
from typing import Self

import pytest

from takedown.notice import (
    Notice,
    NoticeKind,
    has_text,
    heading_of,
    kind_of,
    normalize,
    parse,
    question_role,
    received_on,
    repositories_in,
    strip_preambles,
    urls_in,
    without_tags,
)
from tests.samples import (
    COUNTER,
    FORM,
    FREE_FORM,
    LEGACY_FORM,
    PREAMBLE,
    SECOND_PREAMBLE,
)


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("2026-12-03-acme-10.md", NoticeKind.TAKEDOWN),
        ("2026-01-26-acme-counternotice.md", NoticeKind.COUNTER_NOTICE),
        ("2013-02-08-Acme-CounterNotice.markdown", NoticeKind.COUNTER_NOTICE),
        ("2026-01-26-acme-counter.md", NoticeKind.COUNTER_NOTICE),
        ("2026-01-26-acme-counter-notice-2.md", NoticeKind.COUNTER_NOTICE),
        ("2025-02-07-acme-retraction-2.md", NoticeKind.RETRACTION),
        ("2025-02-07-acme-counternotice-retraction.md", NoticeKind.RETRACTION),
        ("2025-02-07-acme-counter-retraction.md", NoticeKind.RETRACTION),
        ("2025-08-13-acme-reversal.md", NoticeKind.REVERSAL),
        ("2025-08-13-counterpoint.md", NoticeKind.TAKEDOWN),
    ],
)
def test_kind(name: str, kind: NoticeKind) -> None:
    assert kind_of(name) is kind


@pytest.mark.parametrize(
    ("name", "heading"),
    [
        ("2026-12-03-take-two-10.md", "Take Two"),
        ("2026-01-26-komet-client-counternotice.md", "Komet Client"),
        ("2025-02-07-index-retraction-2.md", "Index"),
        ("2020-10-23-RIAA-court-order.pdf", "RIAA Court Order"),
        ("2021-05-12-nagravision-4. md", "Nagravision"),
        ("2023-08-11-amazon.com", "Amazon.com"),
        ("2014-08-04-Outfit-7-Limited", "Outfit 7 Limited"),
        ("2026-01-01-2.md", "2026-01-01-2.md"),
    ],
)
def test_heading(name: str, heading: str) -> None:
    assert heading_of(name) == heading


def test_received_date() -> None:
    assert received_on("2026-12-03-acme.md") == date(2026, 12, 3)
    assert received_on("2026-13-45-acme.md") is None
    assert received_on("acme.md") is None


def test_binary_files_are_not_downloaded() -> None:
    assert not has_text("2020/10/2020-10-23-riaa.pdf")
    assert not has_text("2020/10/2020-10-23-riaa.PDF")
    assert has_text("2021/05/2021-05-12-nagravision-4. md")
    assert has_text("2014/2014-08-04-Outfit-7-Limited")


def test_normalize() -> None:
    assert normalize("  **Owner\u2019s**\n<b>Name</b>  ") == "owner's <b>name</b>"
    assert normalize("\uff21\uff23\uff2d\uff25") == "acme"


def test_without_tags() -> None:
    assert without_tags("<b>Acme</b><br/>Widgets") == " Acme  Widgets"
    assert without_tags("if size < 10\n\n> quoted") == "if size < 10\n\n> quoted"


class TestPreambles:
    def test_stacked_preambles_are_removed(self: Self) -> None:
        assert strip_preambles(PREAMBLE + SECOND_PREAMBLE + "Body").strip() == "Body"

    def test_unknown_opener_is_kept(self: Self) -> None:
        body = "A note from the submitter\n\n---\n\nBody"

        assert strip_preambles(body) == body

    def test_opener_without_separator_is_kept(self: Self) -> None:
        body = "Before disabling any content in relation to this takedown notice\n"

        assert strip_preambles(body) == body

    def test_follow_up_paragraph_is_removed(self: Self) -> None:
        body: str = (
            "One or more repositories in this DMCA takedown notice has been "
            "processed in accordance with a policy.\n\n"
            "You can learn more in [a policy](https://docs.example/policy).  \n  \n"
            "---  \n\nBody"
        )

        assert strip_preambles(body).strip() == "Body"

    def test_rule_after_the_submitters_text_does_not_end_a_preamble(self: Self) -> None:
        body: str = (
            "Note: Because the reported network was larger than one hundred "
            "repositories, the whole network was processed.\n\n"
            "Hello, this is a notice from Globex.\n\n---\n\nSignature"
        )

        assert strip_preambles(body) == body
        assert "Globex" in parse("2026/12/2026-12-03-x.md", body).text


class TestQuestions:
    def test_catalogue_ignores_quotes_markup_and_case(self: Self) -> None:
        assert (
            question_role(
                "Do you have the alleged infringer\u2019s contact information?"
            )
            is not None
        )
        assert (
            question_role("I have taken <a href='x'>FAIR USE</a> into it.") is not None
        )
        assert question_role("Something else entirely.") is None

    def test_questions_are_not_matched_text(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-acme.md", PREAMBLE + FORM)

        assert notice.form
        assert "npm" not in notice.text
        assert "perjury" not in notice.text
        assert "fork" not in notice.text.lower()
        assert "preamble" not in notice.text
        assert "contacted the owners" not in notice.text
        assert "Roadrunner physics engine" in notice.text
        assert "GitHub" in notice.text, "answers are the submitter's text"

    def test_unknown_bold_question_is_excluded(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-globex.md", FREE_FORM)

        assert "Copyright Owner" not in notice.text
        assert "Globex Corporation" in notice.text

    def test_statement_answers_are_excluded(self: Self) -> None:
        notice = parse("2016/2016-01-01-gizmo.md", LEGACY_FORM)

        assert "good faith" not in notice.text
        assert "Gizmo toolkit" in notice.text

    def test_text_after_a_statement_answer_is_kept(self: Self) -> None:
        notice: Notice = parse(
            "2016/2016-01-01-gizmo.md",
            LEGACY_FORM
            + "\nThe copy is distributed by Globex.\n\n**Sincerely.**\n\nA. Gizmo\n",
        )

        assert "good faith" not in notice.text
        assert "distributed by Globex" in notice.text
        assert "A. Gizmo" in notice.text

    def test_inline_statement_answer_is_excluded(self: Self) -> None:
        notice: Notice = parse(
            "2016/2016-01-01-gizmo.md",
            '**Type (or copy and paste) the following statement: "I swear."** '
            "I swear.\n\nGlobex copied it.",
        )

        assert notice.text == "Globex copied it."

    def test_inline_answers(self: Self) -> None:
        notice = parse("2016/2016-01-01-gizmo.md", LEGACY_FORM)

        assert notice.original_work == ("https://gizmo.example/toolkit",)
        assert "Yes" in notice.text


class TestExtraction:
    def test_form_reported_repositories(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-acme.md", FORM)

        assert notice.repositories_reported
        assert notice.repositories == (
            "coyote/roadrunner-clone",
            "wile/roadrunner-clone",
        ), "placeholders dropped, .git stripped, duplicates ignore case"
        assert notice.original_work == (
            "https://acme.example/roadrunner",
            "https://mirror.example/rr",
        )
        assert notice.ownership is not None
        assert notice.ownership.startswith("I am counsel for Acme Widgets")

    def test_file_urls_give_their_repository(self: Self) -> None:
        notice = parse("2016/2016-01-01-gizmo.md", LEGACY_FORM)

        assert notice.repositories == ("someone/gizmo-copy",)

    def test_counter_notice(self: Self) -> None:
        notice = parse("2026/01/2026-01-26-hobbyist-counternotice.md", COUNTER)

        assert notice.kind is NoticeKind.COUNTER_NOTICE
        assert notice.repositories == ("hobbyist/emulator",)
        assert notice.ownership == "I wrote every line of this emulator myself."

    def test_free_form_mentions(self: Self) -> None:
        notice = parse("2026/12/2026-12-03-globex.md", FREE_FORM)

        assert not notice.form
        assert not notice.repositories_reported
        assert notice.ownership is None
        assert notice.repositories == ("hank/globex-tools", "scorpio/doomsday")

    def test_filename_only(self: Self) -> None:
        notice = parse("2020/10/2020-10-23-riaa-reversal.pdf")

        assert notice.kind is NoticeKind.REVERSAL
        assert notice.heading == "Riaa"
        assert notice.text == ""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("https://github.com/[private]/repo", ()),
            ("https://github.com/owner/[invalid]", ()),
            ("github.com/a/b and github.com/A/B.git", ("a/b",)),
            ("https://github.com/orgs/acme/people", ()),
            ("https://gist.github.com/a/b", ()),
            ("https://github.com/a/.", ()),
        ],
    )
    def test_repository_urls(self: Self, text: str, expected: tuple[str, ...]) -> None:
        assert repositories_in(text) == expected

    def test_urls(self: Self) -> None:
        assert urls_in("see https://a.example/x. Or (https://b.example/y).") == (
            "https://a.example/x",
            "https://b.example/y",
        )
