"""Deterministic checks that a value came from the person (no model call).

The updater uses these to decide whether a proposed value is the person's own: the quote must be in
their message (after pasted papers are masked out), and for protected slots the value must be in
the quote. Everything here is pure string work, so it is fast and testable. When a check cannot be
sure, it says no: the value is then asked for again rather than taken.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal, NamedTuple

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-", "\u2212": "-"})  # fmt: skip
"""One character for one: translated text keeps its length, so positions hold in the original."""
_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9}  # fmt: skip
_TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}  # fmt: skip
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_WORDS = {**_UNITS, **_TEENS, **_TENS, "a": 1, "an": 1}
_SINGLE = sorted([*_UNITS, *_TEENS, "an", "a"], key=len, reverse=True)
_NUM = (
    r"(?<![\w-])(\d+(?:\.\d+)?|(?:" + "|".join(_TENS) + r")(?:[- ](?:" + "|".join(_UNITS)
    + r"))?|" + "|".join(_SINGLE) + r")(?![\w-])"
)  # fmt: skip
"""A number in digits or words, taken whole: "twenty-five" is 25, never its "five"."""
_STOP = frozenset({
    "a", "an", "and", "any", "all", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "it", "of", "on", "or", "only", "our", "the", "their", "them", "these", "those", "to",
    "with", "we", "i", "me", "my",
})  # fmt: skip
SYNONYMS: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = (
    (frozenset({"randomized controlled trial", "randomised controlled trial", "rct", "rcts"}),
     re.compile(r"\b(RCTs?|randomi[sz]ed controlled trials?)\b", re.IGNORECASE)),
    (frozenset({"united states", "us", "usa", "u.s.", "u.s", "america"}),
     re.compile(r"\b(US|USA|U\.S\.(A\.)?)(?![\w])|\b(?i:united states)\b|"
                r"(?<![Ll]atin )(?<![Ss]outh )(?<![Cc]entral )(?<![Nn]orth )\b(?i:america)\b")),
    (frozenset({"united kingdom", "uk", "u.k.", "britain", "great britain"}),
     re.compile(r"\b(UK|U\.K\.)(?![\w])|\b(?i:united kingdom|britain)\b")),
    (frozenset({"grey literature", "gray literature"}),
     re.compile(r"\b(grey|gray) literature\b", re.IGNORECASE)),
)  # fmt: skip
"""Names that count as the same value, with the pattern that finds one in the person's original
text. "US" and "UK" must be written in capitals, so the pronoun "us" never names a country, and
"America" after Latin, South, Central or North is not the United States."""

Dimension = Literal["years", "evidence", "places", "languages"]
_DIMENSION_WORDS: dict[str, str] = {
    "years": r"(?:years?|dates?|time period|periods?|publication (?:years?|dates?))",
    "evidence": r"(?:types? of (?:evidence|stud(?:y|ies))|evidence|stud(?:y|ies)|designs?|"
    r"kinds? of stud(?:y|ies))",
    "places": r"(?:countr(?:y|ies)|regions?|places?|locations?|geograph(?:y|ies))",
    "languages": r"(?:languages?)",
}
_LANGUAGE_NAMES = (
    r"(?:english|spanish|french|german|portuguese|chinese|mandarin|japanese|korean|arabic|russian|"
    r"italian|dutch|hindi|turkish|polish|swedish)"
)
_LEAD = r"\s*(?:(?:is|are) (?:fine|ok|okay)|at all|in the world|worldwide)?\s*"


def _other_dimension(dimension: str) -> str:
    """A phrase about a different dimension than ``dimension``: a language ("in English", "English
    only") unless languages are asked about, or a no-limit phrase on another dimension's word."""
    words = "|".join(w for d, w in _DIMENSION_WORDS.items() if d != dimension)
    free = (
        rf"(?:(?:any|all|every)\s+(?:{words})|"
        rf"no\s+(?:limits?|restrictions?)\s+(?:on|for)\s+(?:the\s+)?(?:{words}))"
    )
    parts = [free]
    if dimension != "languages":
        parts.append(
            rf"(?:only\s+)?(?:in\s+)?{_LANGUAGE_NAMES}(?:\s+only)?(?:\s+(?:papers|studies))?"
        )
    return rf"(?:and\s+)?(?:{'|'.join(parts)})"


def _harmless_tail(rest: str, dimension: str) -> bool:
    """What follows a no-limit phrase is harmless: optionally "is fine", "at all" or "in the
    world", then zero or more ", <another dimension>" parts, then the end of the sentence (a
    question is not an answer). Anything else ("in Europe", ", English only" for languages, a
    second comma before "but not China") may state a limit, so the person is asked again."""
    other = _other_dimension(dimension)
    return bool(re.fullmatch(rf"{_LEAD}(?:,\s*{other}\s*)*(?:[.;!]\s*.*)?", rest, re.S))


_BARE_NO_LIMIT = re.compile(
    r"^\W*(any|all|anything|everything|no limits?|no restrictions?|unrestricted|"
    r"(?:it )?doesn'?t matter|does not matter|no preference)\W*$"
)
DELEGATION = re.compile(
    r"\b(you (?:pick|choose|decide)|up to you|your (?:call|choice)|you tell me|i don't mind|"
    r"whatever (?:makes sense|you think|works|is best)|dealer's choice)\b"
)
ALONE = re.compile(
    r"\b(just me|only me|alone|by myself|on my own|myself|only i|just i|i will be screening|"
    r"i'?ll be screening|i'?ll screen|i will screen|one person|just one)\b"
)
_WITH_OTHERS = re.compile(
    r"\b(me|myself|i)\b[^.;]*\b(and|plus|with|along with)\b|\b(and|plus|with)\s+(me|myself|i)\b|"
    r"\+|\bnot (?:just|only) (?:me|i)\b|\bnot (?:alone|by myself|on my own)\b|\balongside\b"
)
"""Others named with the person, in either order, or a denied "just me": not a count of one."""
NEGATION = re.compile(
    r"(\b(no|not|nope|wrong|incorrect|none|never|neither|nor|cannot|change)\b|n't\b)"
)
_YES = re.compile(
    r"^\W*(yes|yeah|yep|yup|correct(?=\s*(?:$|[.,;!]))|right|exactly"
    r"|that'?s (?:right|correct|it)|looks (?:good|right)|confirmed|ok|okay|sure|approved?)\b"
)


def normalise(text: str) -> str:
    """Lower case, straight quotes and hyphens, single spaces."""
    return " ".join(text.translate(_QUOTES).lower().split())


def _bare(quote: str) -> str:
    return normalise(quote).strip(" .,;:!?\"'")


def contains(haystack: str, quote: str) -> bool:
    """Whether ``quote`` is in ``haystack`` once both are normalised (an empty quote never is)."""
    q = _bare(quote)
    return bool(q) and q in normalise(haystack)


def _phrase(text: str) -> re.Pattern[str]:
    """A pattern that finds ``text`` in original text: any case, any run of spaces."""
    words = normalise(text).split()
    return re.compile(r"\s+".join(re.escape(w) for w in words), re.IGNORECASE)


class Masked(NamedTuple):
    """The person's own words, the pasted papers cut out of them, and spans that were not found."""

    own: str
    papers: list[str]
    unmatched: list[tuple[str, str]]


def mask_papers(message: str, spans: Iterable[tuple[str, str]]) -> Masked:
    """Cut each pasted paper, from its opening words to its closing words, out of ``message``.

    The closing words are looked for after the opening, and the last of them before the next
    paper's opening is taken, so closing words that also occur inside the paper still cut it whole.
    The cut texts and the rest keep the person's original wording and case. A span whose words are
    not found is returned in ``unmatched``: paper text may then still be in ``own``, and the updater
    refuses protected values from that message.
    """
    text = message.translate(_QUOTES)
    wanted = [(o, c) for o, c in spans if o.strip() and c.strip()]
    openings = [_phrase(o).search(text) for o, _ in wanted]
    starts = sorted(m.start() for m in openings if m)
    found: list[tuple[int, int]] = []
    unmatched = [(o, c) for o, c in spans if not (o.strip() and c.strip())]
    for (opening, closing), m in zip(wanted, openings, strict=True):
        if m is None:
            unmatched.append((opening, closing))
            continue
        limit = min([s for s in starts if s > m.start()] or [len(text)])
        ends = [c.end() for c in _phrase(closing).finditer(text, m.start(), limit)]
        if not ends:
            unmatched.append((opening, closing))
            continue
        found.append((m.start(), max(ends[-1], m.end())))
    own, at = [], 0
    for start, end in sorted(found):
        own.append(message[at:start])
        at = max(at, end)
    own.append(message[at:])
    rest = " ".join(part.strip() for part in own if part.strip())
    return Masked(rest, [message[s:e] for s, e in found], unmatched)


def sentence_of(message: str, quote: str) -> str:
    """The sentence of ``message`` that holds ``quote`` (the whole message if it spans several)."""
    low, q = normalise(message), _bare(quote)
    at = low.find(q) if q else -1
    if at < 0:
        return low
    starts = [m.end() for m in re.finditer(r"[.!?;]\s", low[:at])]
    stop = re.search(r"[.!?;](\s|$)", low[at + len(q) :])
    return low[starts[-1] if starts else 0 : at + len(q) + (stop.start() if stop else len(low))]


def delegates(message: str, quote: str) -> bool:
    """Whether the sentence holding ``quote`` hands the choice to the agent ("you pick")."""
    return bool(DELEGATION.search(sentence_of(message, quote)))


def _words(text: str) -> list[str]:
    found = (w.strip(".") for w in re.findall(r"[a-z0-9.']+", normalise(text)))
    return [w for w in found if w and w not in _STOP]


def words_in_quote(value: str, quote: str) -> bool:
    """Every meaningful word of ``value`` is in ``quote``, or ``quote`` names the same thing as
    ``value`` by a synonym (found in the quote's original text, see :data:`SYNONYMS`)."""
    v = " ".join(w for w in normalise(value).split() if w not in _STOP)  # "the US", "US only"
    for names, pattern in SYNONYMS:
        if v in names:  # decided by the pattern alone: "us" the pronoun never names the country
            return bool(pattern.search(quote.translate(_QUOTES)))
    qwords = set(_words(quote))
    words = _words(v)
    if {"us", "uk", "u.s", "u.k"} & set(words):  # a country name only through its capital pattern
        return False
    return bool(words) and all(w in qwords for w in words)


def _number(token: str) -> float:
    if token[0].isdigit():
        return float(token)
    return float(sum(_WORDS[p] for p in token.replace("-", " ").split()))


def years_in(quote: str) -> set[int]:
    """Four-digit years (1800 to 2199) written in ``quote``."""
    return {int(y) for y in re.findall(r"\b(1[89]\d\d|2[01]\d\d)s?\b", normalise(quote))}


def last_years(quote: str) -> int | None:
    """N in "the last N years" / "past N years" / "N years back", if the quote says so."""
    q = normalise(quote)
    m = re.search(rf"\b(?:last|past|previous|recent)\s+{_NUM}\s+years?\b", q)
    m = m or re.search(rf"{_NUM}\s+years?\s+(?:back|ago)\b", q)
    return int(_number(m.group(1))) if m else None


def says_no_limit(quote: str, dimension: Dimension) -> bool:
    """Whether ``quote`` says there is no limit on ``dimension``: a bare "any" or "no limit" as the
    whole answer, or a no-limit word that applies to it ("any country", "no limit on dates",
    "languages: any"). A negation earlier in the sentence ("we can't read all languages"), a
    question, or anything after the phrase but other dimensions ("any country, in Europe", "any
    country, in English, but not China") mean it does not count."""
    q = normalise(quote)
    if _BARE_NO_LIMIT.match(q):
        return True
    d = _DIMENSION_WORDS[dimension]
    limit = r"(?:limits?|restrictions?|cut-?off)"
    free = (
        rf"\b(?:any|all|every)\s+{d}\b",
        rf"\bno\s+{limit}\s+(?:on|for)\s+(?:the\s+)?{d}\b",
        rf"\b{d}\s*(?::|-|are|is)?\s*(?:any|unrestricted|no limit|doesn'?t matter)\b",
    )
    for pattern in free:
        for m in re.finditer(pattern, q):
            sentence = re.split(r"[.;!?]", q[: m.start()])[-1]
            before = re.sub(rf"\bno\s+{limit}\s+(?:on|for)\b", " ", sentence)
            if NEGATION.search(before):  # "we can't, realistically, read all languages"
                continue
            tail = q[m.end() :]
            end = re.search(r"[.;!?]", tail)
            if end and end.group() == "?":  # "should we include all languages?"
                continue
            if _harmless_tail(tail, dimension):
                return True
    return False


def screeners_in(quote: str) -> int | None:
    """The number of screeners ``quote`` states ("just me" is 1; "me and two others" is none)."""
    q = normalise(quote)
    people = r"(?:people|persons?|screeners?|reviewers?|of us|researchers?|staff|analysts?)"
    if _WITH_OTHERS.search(q) or re.search(rf"{_NUM}\s*(?:or|to|-|and)\s*{_NUM}(?:\s|$|\W)", q):
        return None  # others named, a denied "just me", or a range ("two or three reviewers")
    m = re.search(rf"{_NUM}\s+{people}\b", q)
    if m:
        return int(_number(m.group(1)))
    if ALONE.search(q):
        return 1
    bare = re.fullmatch(rf"\W*{_NUM}\W*", q)
    return int(_number(bare.group(1))) if bare else None


def weeks_in(quote: str) -> float | None:
    """A duration in ``quote`` in weeks ("2 weeks", "a month", "10 days"); ``None`` for a
    fraction ("half a year"), a range ("3 to 4 weeks") or several durations rather than a wrong
    number."""
    q = normalise(quote)
    if re.search(r"\b(half|quarter)\b|\d/\d", q):
        return None
    if re.search(rf"{_NUM}\s*(?:or|to|-|and)\s*{_NUM}\s*(day|week|month|year)s?\b", q):
        return None  # a range: which end holds is the person's to say
    found = list(re.finditer(rf"{_NUM}\s*(day|week|month|year)s?\b", q))
    if len(found) != 1:
        return None  # none, or several ("1 month and 2 weeks"): asked again, not summed
    m = found[0]
    per = {"day": 1 / 7, "week": 1.0, "month": 52 / 12, "year": 52.0}[m.group(2)]
    return round(_number(m.group(1)) * per, 2)


def affirms(message: str) -> bool:
    """A plain yes: the message opens with it, asks, negates and hesitates about nothing ("that
    can't be right", "is that correct?", "right, let me think" are not a yes). A yes followed by
    a new value ("Yes, from 2010") is a yes to what was shown: the updater applies the new value
    after the read-back, through its own quote checks, so the value shown is replaced."""
    low = normalise(message)
    hesitant = r"\b(but|except|although|however|let me think|not sure|maybe|i guess|hmm|wait)\b"
    if "?" in low or NEGATION.search(low) or re.search(hesitant, low):
        return False  # a yes with a change is not a plain yes: the change is read first
    return bool(_YES.match(low)) and not low.startswith("right now")


def denies(message: str) -> bool:
    """A no to what was shown ("no limit on dates" and "none needed" are answers, not a no)."""
    low = re.sub(
        r"\bno (?:limits?|restrictions?|preference)\b|\bnone needed\b", "", normalise(message)
    )
    return bool(NEGATION.search(low)) and not affirms(message)
