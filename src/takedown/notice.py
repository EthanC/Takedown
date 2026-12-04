"""Parse a DMCA notice's filename and body into a ``Notice``.

Notices come in two shapes. Most are rendered from GitHub's web form: each
question is a bold paragraph followed by the submitter's answer. About a quarter
are free-form letters. GitHub sometimes prefixes either with a preamble of its own,
separated from the notice by a ``---`` line.

Only text the submitter wrote is kept for keyword matching: GitHub's preambles and
form questions would otherwise match common keywords in every notice. Anything the
parser does not recognise is kept, because a missed notice is worse than an extra
one.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from enum import Enum, StrEnum, auto
from pathlib import PurePosixPath
from typing import Self

# GitHub's own filename classifier (.github/script/validate-filepaths), which
# matches anywhere in the filename, case-insensitively.
_KIND_PATTERN: re.Pattern[str] = re.compile(
    r"(CounterNotice-Retraction|CounterNotice-Reversal|Counter-Retraction"
    r"|Retraction|CounterNotice|Reversal)",
    re.IGNORECASE,
)
# A few counter notices are named with a bare "-counter" (or "-counter-notice")
# suffix, which GitHub's classifier misses.
_COUNTER_SUFFIX: re.Pattern[str] = re.compile(
    r"-counter(?:-notice)?(?:-\d+)?$", re.IGNORECASE
)
_DATE: re.Pattern[str] = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_SLUG_SUFFIX: re.Pattern[str] = re.compile(
    r"(?:-\d+|-(?:counter-?notice|counter|retraction|reversal|reversed|retracted))$",
    re.IGNORECASE,
)
_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".txt"})
# Files GitHub publishes that are not text; they are matched on filename only.
BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".zip"}
)

# The openers of GitHub's own notes placed above a notice, each ended by a "---"
# line. Normalised with ``normalize``.
PREAMBLE_OPENERS: tuple[str, ...] = (
    "before disabling any content in relation to this takedown notice",
    "while github did not find sufficient information to determine a valid",
    "one or more repositories in this dmca takedown notice has been processed",
    "in response to the dmca takedown notice below, github determined",
    "note: because the",
)
# The openers of the only other paragraphs GitHub writes between a preamble's
# opener and its "---" line. Normalised with ``normalize``.
PREAMBLE_CONTINUATIONS: tuple[str, ...] = (
    "to learn about when and why github may process some notices this way",
    "you can learn more in",
)

_RULE: re.Pattern[str] = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
# Paragraphs are separated by lines holding nothing but whitespace.
_PARAGRAPH_BREAK: re.Pattern[str] = re.compile(r"\n[ \t\u00a0]*\n")
# An HTML tag on one line. "<" followed by anything but a letter or "/" is text
# ("size < 10"), as is a bracket left open at the end of its line.
_HTML_TAG: re.Pattern[str] = re.compile(r"</?[A-Za-z][^<>\n]*>")
_WHITESPACE: re.Pattern[str] = re.compile(r"\s+")
_QUOTES: dict[int, str] = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u2033": '"',
    }
)
_PLACEHOLDERS: re.Pattern[str] = re.compile(r"\[(?:private|invalid)\]", re.IGNORECASE)
_URL: re.Pattern[str] = re.compile(r"https?://[^\s<>\"'`\]\[(){}|\\^]+", re.IGNORECASE)
_REPOSITORY_URL: re.Pattern[str] = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?github\.com/"
    r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
    r"(?P<repo>[A-Za-z0-9._-]{1,100})",
    re.IGNORECASE,
)
# First path segments of github.com URLs that are not users or organizations.
_RESERVED_OWNERS: frozenset[str] = frozenset(
    {
        "about",
        "apps",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "issues",
        "login",
        "marketplace",
        "new",
        "notifications",
        "organizations",
        "orgs",
        "pricing",
        "pulls",
        "search",
        "security",
        "settings",
        "site",
        "sponsors",
        "topics",
        "trending",
    }
)


class NoticeKind(StrEnum):
    """What a notice is, from its filename."""

    TAKEDOWN = auto()
    COUNTER_NOTICE = auto()
    RETRACTION = auto()
    REVERSAL = auto()

    @property
    def label(self: Self) -> str:
        """Describe the kind for people."""
        return {
            NoticeKind.TAKEDOWN: "Takedown Notice",
            NoticeKind.COUNTER_NOTICE: "Counter Notice",
            NoticeKind.RETRACTION: "Retraction",
            NoticeKind.REVERSAL: "Reversal",
        }[self]


class Role(Enum):
    """What a form question asks for, and so what its answer is used for."""

    OTHER = auto()
    OWNERSHIP = auto()
    """The submitter's relationship to the work, quoted in notifications."""
    REPOSITORIES = auto()
    """URLs of the repositories or files reported."""
    ORIGINAL_WORK = auto()
    """Where the original work is available online."""
    STATEMENT = auto()
    """A statement the submitter is asked to copy; the answer repeats GitHub's text."""


# Prefixes of the questions GitHub's takedown and counter notice forms have asked,
# normalised with ``normalize``. A bold paragraph starting with one of these is a
# question. Keep entries ASCII and lowercase.
QUESTIONS: tuple[tuple[str, Role], ...] = (
    ("please describe the nature of your copyright ownership", Role.OWNERSHIP),
    ("please describe the nature of your content ownership", Role.OWNERSHIP),
    ("identify the full repository url that is infringing", Role.REPOSITORIES),
    ("identify only the specific file urls within the repository", Role.REPOSITORIES),
    ("what files should be taken down?", Role.REPOSITORIES),
    ("what files were taken down?", Role.REPOSITORIES),
    ("if you are reporting an allegedly infringing fork", Role.REPOSITORIES),
    ("have you searched for any forks of the allegedly infringing", Role.REPOSITORIES),
    ("if the original work referenced above is available online", Role.ORIGINAL_WORK),
    ("what work was allegedly infringed?", Role.ORIGINAL_WORK),
    ("type (or copy and paste) the following statement", Role.STATEMENT),
    ("are you the copyright holder or authorized to act", Role.OTHER),
    ("are you the copyright owner or authorized to act", Role.OTHER),
    ("are you the owner of the content that has been disabled", Role.OTHER),
    ("are you submitting a revised dmca notice", Role.OTHER),
    ("please provide the zendesk ticket number", Role.OTHER),
    ("please provide a link to your previously submitted notice", Role.OTHER),
    ("does your claim involve content on github or npm", Role.OTHER),
    (
        "please provide a detailed description of the original copyrighted work",
        Role.OTHER,
    ),
    ("we ask that a dmca takedown notice list every specific file", Role.OTHER),
    ("based on the above, i confirm that", Role.OTHER),
    ("based on the representative number of forks i have reviewed", Role.OTHER),
    ("do you claim to have any technological measures in place", Role.OTHER),
    ("what technological measures do you have in place", Role.OTHER),
    ("how is the accused project designed to circumvent", Role.OTHER),
    ("is the work licensed under an open source license", Role.OTHER),
    ("which license?", Role.OTHER),
    ("how do you believe the license is being violated", Role.OTHER),
    ("what changes can be made to bring the project into compliance", Role.OTHER),
    ("what would be the best solution for the alleged infringement", Role.OTHER),
    ("do you have the alleged infringer's contact information", Role.OTHER),
    ("i have a good faith belief that use of the copyrighted materials", Role.OTHER),
    ("i have taken fair", Role.OTHER),
    ("i swear, under penalty of perjury", Role.OTHER),
    ("i have read and understand github's guide", Role.OTHER),
    ("please confirm that you have you have read our guide", Role.OTHER),
    ("please confirm that you have read our guide", Role.OTHER),
    ("so that we can get back to you, please provide", Role.OTHER),
    ("so that the complaining party can get back to you", Role.OTHER),
    ("please type your full name for your signature", Role.OTHER),
    ("please type your full legal name", Role.OTHER),
    ("i consent to the jurisdiction of federal district court", Role.OTHER),
    ("do you want to make changes to your repository or", Role.OTHER),
    ("is there anything else you think we should know", Role.OTHER),
    ("please explain why you believe the material was removed", Role.OTHER),
    ("describe the change.", Role.OTHER),
)


@dataclass(frozen=True, slots=True)
class Notice:
    """A parsed DMCA notice."""

    path: str
    """Path in the DMCA repository."""
    name: str
    """The filename, as GitHub published it."""
    kind: NoticeKind
    heading: str
    """The claimant, from the filename (``2026-12-03-take-two-10.md`` is
    ``Take Two``)."""
    received: date | None
    """The date GitHub received the notice, from the filename."""
    text: str = ""
    """What the submitter wrote: answers and free-form text, without GitHub's
    questions and preambles. Matched against keywords."""
    form: bool = False
    """Whether the notice was submitted through GitHub's web form."""
    ownership: str | None = None
    """The answer describing the submitter's ownership or authorization."""
    repositories: tuple[str, ...] = ()
    """``owner/repo`` of each reported repository, without duplicates."""
    repositories_reported: bool = True
    """Whether ``repositories`` come from the form's reported-URL answers, rather
    than every repository mentioned anywhere in the notice."""
    original_work: tuple[str, ...] = field(default=())
    """URLs where the original work is available online."""


def normalize(text: str) -> str:
    """Normalise text for comparison.

    Applies NFKC, straightens quotes, removes ``**``, collapses whitespace, and
    casefolds. Angle brackets are kept: submitters put email addresses and URLs
    in them (see ``without_tags``).

    Args:
        text: The text to normalise.

    Returns:
        The normalised text.
    """
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).replace("**", "")

    return _WHITESPACE.sub(" ", text).strip().casefold()


def without_tags(text: str) -> str:
    """Replace each HTML tag with a space.

    This also removes text that only looks like a tag, such as
    ``<legal@acme.example>``, so match keywords against the text as written too.

    Args:
        text: Text that may contain HTML.

    Returns:
        The text without tags.
    """
    return _HTML_TAG.sub(" ", text)


def kind_of(name: str) -> NoticeKind:
    """Classify a notice by its filename.

    Args:
        name: The notice's filename.

    Returns:
        The notice's kind.
    """
    if (match := _KIND_PATTERN.search(name)) is not None:
        found: str = str(match.group(1)).lower()

        if "retraction" in found:
            return NoticeKind.RETRACTION

        if "reversal" in found:
            return NoticeKind.REVERSAL

        return NoticeKind.COUNTER_NOTICE

    if _COUNTER_SUFFIX.search(_stem(name)) is not None:
        return NoticeKind.COUNTER_NOTICE

    return NoticeKind.TAKEDOWN


def received_on(name: str) -> date | None:
    """Read the date a notice was received from its filename.

    Args:
        name: The notice's filename.

    Returns:
        The date, or ``None`` when the filename has no valid date.
    """
    if (match := _DATE.search(name)) is None:
        return None

    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def heading_of(name: str) -> str:
    """Name the claimant from a notice's filename.

    The date, trailing sequence numbers, and kind suffixes are removed, and each
    word is capitalised unless it already contains capitals.

    Args:
        name: The notice's filename.

    Returns:
        The heading, or the filename itself when nothing is left.
    """
    slug: str = _stem(name)

    if (match := _DATE.match(slug)) is not None:
        slug = slug[match.end() :]

    slug = slug.strip("-_ ")

    while (stripped := _SLUG_SUFFIX.sub("", slug)) != slug:
        slug = stripped

    words: list[str] = [w for w in re.split(r"[-_\s]+", slug) if w]

    if not words or slug.isdigit():
        return name

    return " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in words)


def has_text(path: str) -> bool:
    """Decide whether a notice's body is worth downloading.

    Args:
        path: The notice's path.

    Returns:
        ``False`` for PDFs and images, which are matched on filename only.
    """
    return _suffix(PurePosixPath(path).name) not in BINARY_EXTENSIONS


def parse(path: str, body: str | None = None) -> Notice:
    """Parse a notice.

    Args:
        path: The notice's path in the DMCA repository.
        body: The notice's contents, or ``None`` when only the filename is known.

    Returns:
        The parsed notice.
    """
    name: str = PurePosixPath(path).name
    kind: NoticeKind = kind_of(name)
    heading: str = heading_of(name)
    received: date | None = received_on(name)

    if body is None:
        return Notice(
            path=path, name=name, kind=kind, heading=heading, received=received
        )

    sections: _Sections = _split(strip_preambles(body))
    repositories: tuple[str, ...] = repositories_in(
        "\n".join(sections.answers[Role.REPOSITORIES])
    )
    reported: bool = sections.form and bool(repositories)

    if not reported:
        repositories = repositories_in(sections.free)

    ownership: str = " ".join(sections.answers[Role.OWNERSHIP]).strip()

    return Notice(
        path=path,
        name=name,
        kind=kind,
        heading=heading,
        received=received,
        text=sections.free,
        form=sections.form,
        ownership=ownership or None,
        repositories=repositories,
        repositories_reported=reported,
        original_work=urls_in("\n".join(sections.answers[Role.ORIGINAL_WORK])),
    )


def strip_preambles(body: str) -> str:
    """Remove GitHub's own notes from the top of a notice.

    A leading block is removed only when it starts with a known opener and is
    ended by a ``---`` line, with nothing but GitHub's own paragraphs in between;
    several may be stacked.

    Args:
        body: The notice's contents.

    Returns:
        The contents without preambles.
    """
    lines: list[str] = body.lstrip("﻿").replace("\r\n", "\n").split("\n")

    while True:
        start: int = next((i for i, line in enumerate(lines) if line.strip()), 0)

        if start >= len(lines) or not normalize(lines[start]).startswith(
            PREAMBLE_OPENERS
        ):
            break

        end: int | None = _preamble_end(lines, start)

        if end is None:
            break

        lines = lines[end + 1 :]

    return "\n".join(lines)


def question_role(text: str) -> Role | None:
    """Recognise a form question.

    Args:
        text: The bold text, as written.

    Returns:
        What the question asks for, or ``None`` when it is not a known question.
    """
    normalized: str = normalize(without_tags(text))

    for prefix, role in QUESTIONS:
        if normalized.startswith(prefix):
            return role

    return None


def repositories_in(text: str) -> tuple[str, ...]:
    """Find the repositories linked in some text.

    Placeholders such as ``[private]`` never form part of a repository.

    Args:
        text: Text containing github.com URLs.

    Returns:
        Each ``owner/repo`` once, in order of first appearance.
    """
    found: dict[str, str] = {}

    for match in _REPOSITORY_URL.finditer(_PLACEHOLDERS.sub(" ", text)):
        owner: str = str(match.group("owner"))
        repo: str = str(match.group("repo")).removesuffix(".git").rstrip(".")

        if owner.lower() in _RESERVED_OWNERS or repo in {"", ".", ".."}:
            continue

        found.setdefault(f"{owner}/{repo}".lower(), f"{owner}/{repo}")

    return tuple(found.values())


def urls_in(text: str) -> tuple[str, ...]:
    """Find the URLs in some text.

    Args:
        text: Text containing URLs.

    Returns:
        Each URL once, in order, without trailing punctuation.
    """
    found: dict[str, None] = {}

    for match in _URL.finditer(_PLACEHOLDERS.sub(" ", text)):
        found.setdefault(match.group(0).rstrip(".,;:!?*_~"), None)

    return tuple(found)


@dataclass(slots=True)
class _Sections:
    """A notice body divided into questions and answers."""

    form: bool = False
    free: str = ""
    answers: dict[Role, list[str]] = field(
        default_factory=lambda: {role: [] for role in Role}
    )


def _split(body: str) -> _Sections:
    """Divide a body into answers by question, and keep the submitter's text."""
    sections: _Sections = _Sections()
    kept: list[str] = []
    role: Role | None = None

    for paragraph in _PARAGRAPH_BREAK.split(body):
        text: str = str(paragraph).strip()

        if (question := _question(text)) is not None:
            role, rest, known = question
            sections.form = sections.form or known
            text = rest.strip()

        if not text:
            continue

        # The answer to a statement question retypes the statement GitHub asked
        # for. Only that one paragraph is dropped; what follows is kept.
        if role is Role.STATEMENT:
            role = None

            continue

        sections.answers[role or Role.OTHER].append(text)
        kept.append(text)

    sections.free = "\n\n".join(kept)

    return sections


def _preamble_end(lines: list[str], start: int) -> int | None:
    """Find the ``---`` line that ends the preamble opening at ``lines[start]``.

    Returns ``None`` when a paragraph GitHub is not known to write comes first.
    The rule then belongs to the submitter's text, which must be kept.
    """
    opens_paragraph: bool = False

    for index in range(start + 1, len(lines)):
        line: str = lines[index]

        if _RULE.match(line):
            return index

        if not line.strip():
            opens_paragraph = True

            continue

        if opens_paragraph and not normalize(line).startswith(PREAMBLE_CONTINUATIONS):
            return None

        opens_paragraph = False

    return None


def _question(paragraph: str) -> tuple[Role, str, bool] | None:
    """Split a paragraph into a leading bold question and the rest.

    A bold span opening the paragraph is a question when it is a known form
    question, or when it fills its line and ends with ``?`` or ``:``. The last
    element tells whether the question is a known form question.
    """
    stripped: str = paragraph.lstrip()

    if not stripped.startswith("**"):
        return None

    end: int = stripped.find("**", 2)

    if end == -1:
        return None

    bold: str = stripped[2:end]
    rest: str = stripped[end + 2 :]

    if (role := question_role(bold)) is not None:
        return role, rest, True

    fills_line: bool = rest.split("\n", 1)[0].strip() == ""

    if fills_line and bold.strip().endswith(("?", ":")):
        return Role.OTHER, rest, False

    return None


def _stem(name: str) -> str:
    """Drop a known extension from a filename (``amazon.com`` keeps its suffix)."""
    suffix: str = _suffix(name)

    if suffix in _TEXT_EXTENSIONS or suffix in BINARY_EXTENSIONS:
        return name[: len(name) - len(PurePosixPath(name).suffix)]

    return name


def _suffix(name: str) -> str:
    """Return a filename's extension, lowercase and without stray spaces."""
    return PurePosixPath(name).suffix.replace(" ", "").lower()
