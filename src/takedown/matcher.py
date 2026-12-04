"""Decide which notices an instance is interested in."""

import re
from dataclasses import dataclass
from typing import Self
lazy from collections.abc import Sequence

from takedown.notice import normalize, without_tags
lazy from takedown.config import InstanceSettings
lazy from takedown.notice import Notice

# Keywords shorter than this match inside many unrelated words unless whole_word
# is on ("ea" is in "team" and "search").
SHORT_KEYWORD: int = 3


@dataclass(frozen=True, slots=True)
class Matcher:
    """One instance's keywords and matching options, compiled."""

    keywords: tuple[str, ...]
    """Keywords as configured, for display."""
    patterns: tuple[re.Pattern[str], ...]
    require_all: bool
    match_filename: bool
    match_body: bool

    @classmethod
    def from_settings(cls, settings: InstanceSettings) -> Self:
        """Compile an instance's keywords.

        Args:
            settings: The instance's settings.

        Returns:
            A matcher for the instance.
        """
        return cls(
            keywords=tuple(settings.keywords),
            patterns=tuple(
                _compile(keyword, whole_word=settings.whole_word)
                for keyword in settings.keywords
            ),
            require_all=settings.require_all,
            match_filename=settings.match_filename,
            match_body=settings.match_body,
        )

    def match(self: Self, notice: Notice) -> tuple[str, ...]:
        """Find the keywords a notice matches.

        Args:
            notice: The parsed notice.

        Returns:
            The matching keywords, in configured order. Empty when the notice does
            not match: no keyword matched, or ``require_all`` is set and one did
            not.
        """
        haystacks: list[str] = []

        if self.match_filename:
            haystacks.append(normalize(notice.name))
            haystacks.append(normalize(notice.name.replace("-", " ")))

        if self.match_body:
            # As written, so that <legal@acme.example> is matched, and without
            # HTML, so that a phrase is matched across <b>...</b> or <br>.
            haystacks.append(normalize(notice.text))
            haystacks.append(normalize(without_tags(notice.text)))

        matched: list[str] = [
            keyword
            for keyword, pattern in zip(self.keywords, self.patterns, strict=True)
            if any(pattern.search(haystack) for haystack in haystacks)
        ]

        if self.require_all and len(matched) != len(self.keywords):
            return ()

        return tuple(matched)


def short_keywords(settings: InstanceSettings) -> Sequence[str]:
    """List keywords likely to match unrelated words.

    Args:
        settings: An instance's settings.

    Returns:
        Keywords under ``SHORT_KEYWORD`` characters, when ``whole_word`` is off.
    """
    if settings.whole_word:
        return ()

    return [k for k in settings.keywords if len(normalize(k)) < SHORT_KEYWORD]


def _compile(keyword: str, *, whole_word: bool) -> re.Pattern[str]:
    """Build a pattern that finds a keyword in normalised text."""
    pattern: str = re.escape(normalize(keyword))

    if whole_word:
        pattern = rf"(?<!\w){pattern}(?!\w)"

    return re.compile(pattern)
