"""Deterministic checks that a value came from the person (no model call).

The updater uses these to decide whether a proposed value is the person's own: the quote must be in
their message (after pasted papers are masked out), and for protected slots the value must be in
the quote. Everything here is pure string work, so it is fast and testable.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_QUOTES = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
    }
)
_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "a": 1,
    "an": 1,
}
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(_NUMBERS) + r")"
_STOP = frozenset({
    "a", "an", "and", "any", "all", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "it", "of", "on", "or", "only", "our", "the", "their", "them", "these", "those", "to",
    "with", "we", "i", "me", "my",
})  # fmt: skip
SYNONYMS: tuple[frozenset[str], ...] = (
    frozenset({"randomized controlled trial", "randomised controlled trial", "rct", "rcts"}),
    frozenset({"united states", "us", "usa", "u.s.", "u.s", "america"}),
    frozenset({"united kingdom", "uk", "u.k.", "britain", "great britain"}),
    frozenset({"grey literature", "gray literature", "grey", "gray"}),
)
"""Small groups of names that count as the same value: a value matches a quote holding any name in
its group."""
NO_LIMIT = re.compile(
    r"\b(any|all|no (?:limit|limits|restriction|restrictions|cut-?off)|unrestricted|"
    r"doesn't matter|does not matter|whatever (?:year|country|language)s?)\b"
)
DELEGATION = re.compile(
    r"\b(you (?:pick|choose|decide)|up to you|your (?:call|choice)|you tell me|i don't mind|"
    r"whatever (?:makes sense|you think|works|is best)|dealer's choice)\b"
)
ALONE = re.compile(r"\b(just me|only me|alone|by myself|on my own|myself)\b")
NEGATION = re.compile(r"\b(no|not|nope|wrong|isn't|isnt|incorrect|don't|doesn't|change)\b")
AFFIRM = re.compile(
    r"\b(yes|yeah|yep|correct|right|exactly|that's it|looks good|confirmed|ok|okay)\b"
)


def normalise(text: str) -> str:
    """Lower case, straight quotes and hyphens, single spaces."""
    return " ".join(text.translate(_QUOTES).lower().split())


def contains(haystack: str, quote: str) -> bool:
    """Whether ``quote`` is in ``haystack`` once both are normalised (an empty quote never is)."""
    q = normalise(quote).strip(" .,;:!?\"'")
    return bool(q) and q in normalise(haystack)


def mask_papers(message: str, spans: Iterable[tuple[str, str]]) -> tuple[str, list[str]]:
    """Cut each pasted paper (from its opening words to its closing words) out of ``message``.

    Returns the person's own words and the cut texts. A span whose words are not found is left in
    place: better an unmasked paper than a lost message, and its values still fail other checks.
    """
    own, papers = message, []
    for opening, closing in spans:
        low = normalise(own)
        start = low.find(normalise(opening))
        end = low.find(normalise(closing), max(start, 0))
        if start < 0 or end < 0 or not opening.strip() or not closing.strip():
            continue
        end += len(normalise(closing))
        papers.append(low[start:end])
        own = low[:start] + " " + low[end:]
    return own, papers


def sentence_of(message: str, quote: str) -> str:
    """The sentence of ``message`` that holds ``quote`` (the whole message if it spans several)."""
    low, q = normalise(message), normalise(quote)
    at = low.find(q)
    if at < 0:
        return low
    starts = [m.end() for m in re.finditer(r"[.!?;]\s", low[:at])]
    stop = re.search(r"[.!?;](\s|$)", low[at + len(q) :])
    return low[starts[-1] if starts else 0 : at + len(q) + (stop.start() if stop else len(low))]


def delegates(message: str, quote: str) -> bool:
    """Whether the sentence holding ``quote`` hands the choice to the agent ("you pick")."""
    return bool(DELEGATION.search(sentence_of(message, quote)))


def _words(text: str) -> list[str]:
    return [
        w for w in re.findall(r"[a-z0-9.']+", normalise(text)) if w.strip(".") and w not in _STOP
    ]


def words_in_quote(value: str, quote: str) -> bool:
    """Every meaningful word of ``value`` is in ``quote``, or a synonym of ``value`` is."""
    v, q = normalise(value), normalise(quote)
    qwords = {w.strip(".") for w in re.findall(r"[a-z0-9.']+", q)} | set(re.findall(r"\S+", q))
    for group in SYNONYMS:
        if v in group and any((n in qwords) if " " not in n else (n in q) for n in group):
            return True
    words = [w.strip(".") for w in _words(v)]
    return bool(words) and all(w in qwords for w in words)


def _number(token: str) -> float:
    return float(_NUMBERS[token]) if token in _NUMBERS else float(token)


def years_in(quote: str) -> set[int]:
    """Four-digit years (1800 to 2199) written in ``quote``."""
    return {int(y) for y in re.findall(r"\b(1[89]\d\d|2[01]\d\d)s?\b", normalise(quote))}


def last_years(quote: str) -> int | None:
    """N in "the last N years" / "past N years" / "N years back", if the quote says so."""
    m = re.search(rf"\b(?:last|past|previous|recent)\s+{_NUM}\s+years?\b", normalise(quote))
    m = m or re.search(rf"\b{_NUM}\s+years?\s+(?:back|ago)\b", normalise(quote))
    return int(_number(m.group(1))) if m else None


def says_no_limit(quote: str) -> bool:
    """Whether ``quote`` says there is no limit ("any", "all", "no limit" …)."""
    return bool(NO_LIMIT.search(normalise(quote)))


def screeners_in(quote: str) -> int | None:
    """The number of screeners ``quote`` states ("just me" is 1)."""
    q = normalise(quote)
    if ALONE.search(q):
        return 1
    m = re.search(
        rf"\b{_NUM}\s+(?:people|persons|screeners|reviewers|of us|researchers|staff)\b", q
    )
    if m:
        return int(_number(m.group(1)))
    bare = re.fullmatch(rf"\W*{_NUM}\W*", q)
    return int(_number(bare.group(1))) if bare else None


def weeks_in(quote: str) -> float | None:
    """A duration in ``quote`` in weeks ("2 weeks", "a month", "10 days")."""
    m = re.search(rf"\b{_NUM}\s*(day|week|month|year)s?\b", normalise(quote))
    if not m:
        return None
    per = {"day": 1 / 7, "week": 1.0, "month": 52 / 12, "year": 52.0}[m.group(2)]
    return round(_number(m.group(1)) * per, 2)


def affirms(message: str) -> bool:
    """A plain yes with no negation anywhere in the message ("that's not right" is not a yes)."""
    low = normalise(message)
    return bool(AFFIRM.search(low)) and not NEGATION.search(low)


def denies(message: str) -> bool:
    """A no to what was shown."""
    return bool(NEGATION.search(normalise(message))) and not affirms(message)
