"""The quote check: is a cited quote really on the cited page? (SPEC §3.8 Quote check, rule 2).

:func:`normalise` makes extracted PDF text and a model's quote comparable: Unicode NFKC (the
U+FB01 ``fi`` ligature becomes ``fi``), soft hyphens removed, words hyphenated across a line
break joined, curly quotes and dashes unified, whitespace collapsed; case is kept.
:func:`check_quote` then drops an ellipsis framing the quote (``...`` or ``…`` at either end),
checks an elided quote (an inner ellipsis) fragment by fragment, and compares with every space
removed, since PDF extraction drops spaces (``Ofthe39plausible``) and models add them, and with a
hyphen between a word character and a letter removed (``8B-Instruct``); it looks for the quote:

- ``exact``: on the cited page, or running across a page break into or out of it;
- ``fuzzy``: :func:`partial_ratio` ≥ :data:`FUZZY_RATIO` on the cited page or a page next to it
  (an exact match one page off counts here), or the quote's text on the cited page and its
  neighbours as verbatim pieces in order around a caption or footnote, each gap short and
  starting like one (:func:`_gapped`);
- ``wrong_page``: the same on any other page;
- ``not_found``: none of these (also a quote with no letter or digit, such as a bare ellipsis,
  or a paper with no text).

``not_found`` answers can never be auto-approved (enforced where answers are approved).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from difflib import SequenceMatcher

from pydantic import BaseModel, ConfigDict

from literate.core.models import PageText, QuoteCheck

FUZZY_RATIO = 0.9
"""The least :func:`partial_ratio` that counts as a match (SPEC §3.8)."""

_SINGLE_QUOTES = (0x2018, 0x2019, 0x201A, 0x201B, 0x2032)
_DOUBLE_QUOTES = (0x201C, 0x201D, 0x201E, 0x201F)  # U+2033 is two primes after NFKC
_DASHES = (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2212)
_SOFT_HYPHEN = 0x00AD
_TRANSLATE: dict[int, str | None] = {
    **dict.fromkeys(_SINGLE_QUOTES, "'"),
    **dict.fromkeys(_DOUBLE_QUOTES, '"'),
    **dict.fromkeys(_DASHES, "-"),
    _SOFT_HYPHEN: None,
}
_LINE_HYPHEN = re.compile(r"(\w)[-\u00ad\u2010][ \t]*\r?\n[ \t]*(\w)")
"""A word broken across a line by a hyphen, a soft hyphen or U+2010; joined before translation."""
_SPACE = re.compile(r"\s+")
_INNER_HYPHEN = re.compile(r"(?<=\w)-(?=[^\W\d_])")
"""A hyphen after a word character and before a letter (``8B-Instruct``, ``multi-step``); one
before a digit stays, so a sign touching a word (``to-0.5``) and a range (``3-5``) are kept."""
_FRAMING_ELLIPSIS = re.compile(r"^\s*(?:\.\s*){3,}|(?:\s*\.){3,}\s*$")
"""Three or more dots, spaced or not, at the start or end of a normalised quote (NFKC makes ``…``
three dots). A sentence's own full stop just before a trailing ellipsis (``reasoning....``) goes
too; that is harmless, as a shorter quote is still a substring of the page."""
_ELLIPSIS = re.compile(r"(?:\s*\.){3,}\s*")
"""An inner ellipsis: three or more dots, spaced or not (after the framing ones are dropped)."""
MIN_FRAGMENT = 20
"""The least length, in characters without spaces, of a fragment of an elided quote that counts."""
MIN_PIECE = 20
"""The least length, in characters without spaces (as compared), of every verbatim piece in a
gapped match (H6-15)."""
MAX_GAPS = 3
"""The most gaps a quote may have in a gapped match (H6-15)."""
MAX_GAP = 400
"""The longest gap, in characters without spaces: about a caption or a footnote."""
_FLOAT = re.compile(r"(?:Figure|Fig\.|Table|Tab\.)\d|[*†‡§]")
"""How a gap (squashed) must start: a caption word and its number (``Figure 1:``) or a footnote
symbol. Case-sensitive, so running prose ("tables below are …") is not a float. A footnote number
is never one: in squashed text it cannot be told from a sentence or qualifier that starts with a
number ("3 of the 12", "3 Models failed …"), which may carry the claim (TD-9)."""
_RANK = {"not_found": 0, "wrong_page": 1, "fuzzy": 2, "exact": 3}
"""Checks from weakest to strongest; an elided quote gets its weakest fragment's."""
_WORD = re.compile(r"\w")
"""A letter, digit or underscore: a quote without one (a bare ellipsis, a comma) is never found."""


class QuoteResult(BaseModel):
    """The outcome of one quote check."""

    model_config = ConfigDict(frozen=True)

    check: QuoteCheck
    page: int | None = None
    """Where the quote was found (``None`` for ``not_found``)."""
    ratio: float = 0.0
    """The best :func:`partial_ratio` seen (1.0 for an exact match)."""


class QuotePart(BaseModel):
    """One part of a quote (the whole quote, or a fragment between ellipses) and where it is."""

    model_config = ConfigDict(frozen=True)

    text: str
    """The part as quoted, normalised."""
    check: QuoteCheck
    page: int | None = None
    """Where the part was found (``None`` for ``not_found``)."""
    nearest: str | None = None
    """For a part not found: the longest run of its words that is verbatim on some page, when it
    has :data:`MIN_PIECE` characters or more. It shows where the quote leaves the paper's text."""
    nearest_page: int | None = None


def normalise(text: str) -> str:
    """``text`` made comparable: NFKC, hyphenation joined, quotes and dashes unified, one space."""
    text = unicodedata.normalize("NFKC", text)
    text = _LINE_HYPHEN.sub(r"\1\2", text).translate(_TRANSLATE)
    return _SPACE.sub(" ", text).strip()


def partial_ratio(needle: str, haystack: str) -> float:
    """The best :class:`difflib.SequenceMatcher` ratio of ``needle`` against a same-length window.

    Windows start where ``needle`` and ``haystack`` share a matching block, as fuzzy matchers
    usually do. A ``needle`` at least as long as ``haystack`` is compared whole.
    """
    if not needle or not haystack:
        return 0.0
    if len(needle) >= len(haystack):
        return SequenceMatcher(None, needle, haystack, autojunk=False).ratio()
    blocks = SequenceMatcher(None, needle, haystack, autojunk=False).get_matching_blocks()
    best = 0.0
    last_start = len(haystack) - len(needle)
    seen: set[int] = set()
    for a, b, size in blocks:
        if size == 0:
            continue
        start = min(max(0, b - a), last_start)
        if start in seen:
            continue
        seen.add(start)
        window = haystack[start : start + len(needle)]
        ratio = SequenceMatcher(None, needle, window, autojunk=False).ratio()
        if ratio > best:
            best = ratio
            if best == 1.0:
                break
    return best


def check_quote(quote: str, pages: Sequence[PageText], page: int) -> QuoteResult:
    """Check ``quote`` against the paper's ``pages``, cited at ``page`` (see the module doc).

    A quote that is verbatim as a whole is ``exact`` even if it holds dots (``x1, ..., xn``).
    Otherwise an elided quote (fragments joined by an inner ellipsis) is checked fragment by
    fragment (H6-11): each fragment of :data:`MIN_FRAGMENT` or more characters is checked as a
    quote, and the result is the weakest one's; a shorter fragment must appear verbatim on the
    cited page or a page next to it, or the quote is ``not_found`` (it may hold the claim, such as
    ``99% accuracy``); so is a quote with no long fragment. Fragments need not appear in order.
    """
    texts = {p.page: _squash(normalise(p.text)) for p in pages}
    trimmed = _FRAMING_ELLIPSIS.sub("", normalise(quote))
    whole = _check_needle(_squash(trimmed), texts, page)
    pieces = _ELLIPSIS.split(trimmed)
    if len(pieces) == 1 or whole.check == "exact":  # "x1, ..., xn" may be verbatim
        return whole
    fragments = [f for f in (_squash(p) for p in pieces) if _WORD.search(f)]
    long = [f for f in fragments if len(f) >= MIN_FRAGMENT]
    if not long:
        return QuoteResult(check="not_found")
    near = "".join(texts.get(n, "") for n in (page - 1, page, page + 1))
    if any(len(f) < MIN_FRAGMENT and f not in near for f in fragments):
        return QuoteResult(check="not_found")  # a short fragment ("99% accuracy") is not there
    results = [_check_needle(f, texts, page) for f in long]
    return min(results, key=lambda r: (_RANK[r.check], r.ratio))


def quote_parts(quote: str, pages: Sequence[PageText], page: int) -> list[QuotePart]:
    """``quote`` part by part, to tell its author what failed (the review agent's repair run).

    The parts are the fragments between ellipses (one part for a quote without any), each checked
    as :func:`check_quote` checks a fragment: a fragment of an elided quote shorter than
    :data:`MIN_FRAGMENT` is found only when it is verbatim on the cited page or a page next to it
    (``exact``), never by a fuzzy match, which would pass ``99%`` for the page's ``98%``. A part
    that is ``not_found`` carries the longest run of its words found verbatim on a page, the cited
    page preferred. This explains a result; it never decides one: :func:`check_quote` stays the
    check.
    """
    texts = {p.page: _squash(normalise(p.text)) for p in pages}
    trimmed = _FRAMING_ELLIPSIS.sub("", normalise(quote))
    parts: list[QuotePart] = []
    pieces = [p.strip() for p in _ELLIPSIS.split(trimmed)]
    for piece in pieces:
        if not _WORD.search(piece):
            continue
        needle = _squash(piece)
        if len(pieces) > 1 and len(needle) < MIN_FRAGMENT:
            near = (page, page - 1, page + 1)
            on = next((n for n in near if needle in texts.get(n, "")), None)
            if on is None and needle in "".join(texts.get(n, "") for n in sorted(near)):
                on = page  # across a page break, as check_quote's joined pages find it
            result = QuoteResult(check="not_found" if on is None else "exact", page=on)
        else:
            result = _check_needle(needle, texts, page)
        nearest: tuple[str, int] | None = None
        if result.check == "not_found":
            nearest = _longest_verbatim(piece, texts, page)
        parts.append(
            QuotePart(
                text=piece,
                check=result.check,
                page=result.page,
                nearest=None if nearest is None else nearest[0],
                nearest_page=None if nearest is None else nearest[1],
            )
        )
    return parts


def _longest_verbatim(piece: str, texts: dict[int, str], page: int) -> tuple[str, int] | None:
    """The longest run of whole words of ``piece`` that is verbatim on one page, and that page;
    ``None`` when no run has :data:`MIN_PIECE` characters (as compared). Among equal runs the
    cited page wins, then the lowest page."""
    words = piece.split()
    squashed = [_squash(w) for w in words]
    order = sorted(texts, key=lambda n: (n != page, n))

    def where(first: int, last: int) -> int | None:
        needle = "".join(squashed[first:last])
        return next((n for n in order if needle in texts[n]), None)

    best: tuple[int, int, int, int] | None = None  # length, first, last, page
    last = 0
    for first in range(len(words)):
        last = max(last, first)
        while last < len(words) and where(first, last + 1) is not None:
            last += 1  # a run without its first word is still on the page, so ``last`` never falls
        size = len("".join(squashed[first:last]))
        if last > first and (best is None or size > best[0]):
            found = where(first, last)
            if found is not None:
                best = (size, first, last, found)
    if best is None or best[0] < MIN_PIECE:
        return None
    return " ".join(words[best[1] : best[2]]), best[3]


def _check_needle(needle: str, texts: dict[int, str], page: int) -> QuoteResult:
    """The check of one squashed quote (or fragment) against squashed page ``texts``."""
    if not _WORD.search(needle) or not any(texts.values()):  # blank, or punctuation only
        return QuoteResult(check="not_found")
    cited = texts.get(page)
    if cited is not None and _overlaps_cited(needle, texts, page):
        return QuoteResult(check="exact", page=page, ratio=1.0)
    near = (page, page - 1, page + 1)  # the cited page wins a tie
    best_near = _best(needle, [(n, texts[n]) for n in near if n in texts])
    if best_near[1] < FUZZY_RATIO and cited is not None:  # a slip in a quote across a break
        joined = [texts[page - 1] + cited] if page - 1 in texts else []
        joined += [cited + texts[page + 1]] if page + 1 in texts else []
        across = max((partial_ratio(needle, text) for text in joined), default=0.0)
        if across > best_near[1]:
            best_near = (page, across)
    if best_near[1] >= FUZZY_RATIO:
        return QuoteResult(check="fuzzy", page=best_near[0], ratio=best_near[1])
    if cited is not None:  # a caption or footnote inside the quoted paragraph (H6-15)
        before = texts.get(page - 1, "")
        around = before + cited + texts.get(page + 1, "")
        if _gapped(needle, around, (len(before), len(before) + len(cited))):
            return QuoteResult(check="fuzzy", page=page, ratio=1.0)
    far = _best(needle, [(n, t) for n, t in sorted(texts.items()) if n not in near])
    if far[1] >= FUZZY_RATIO:
        return QuoteResult(check="wrong_page", page=far[0], ratio=far[1])
    return QuoteResult(check="not_found", ratio=max(best_near[1], far[1]))


def _gapped(needle: str, text: str, cited: tuple[int, int]) -> bool:
    """Whether ``needle`` is in ``text`` as verbatim pieces, in order, around floats.

    Each piece is the longest prefix of what is left found after the last piece, and every
    piece has :data:`MIN_PIECE` characters or more. There are at most :data:`MAX_GAPS` gaps, each
    at most :data:`MAX_GAP` characters long and starting like a float (:data:`_FLOAT`: a figure or
    table caption, or a footnote marker), so a gap cannot hide words such as a negation. At least
    one piece lies in ``cited``, the cited page's span of ``text``.
    """
    start = 0
    gaps = 0
    on_cited = False
    first = True
    rest = needle
    while rest:
        low, high = 0, len(rest)
        while low < high:  # the longest prefix of ``rest`` found at or after ``start``
            middle = (low + high + 1) // 2
            if text.find(rest[:middle], start) >= 0:
                low = middle
            else:
                high = middle - 1
        if low < MIN_PIECE:  # the last piece too: a short tail could be found anywhere
            return False
        at = text.find(rest[:low], start)
        if not first and at != start:
            gap = text[start:at]
            gaps += 1
            if gaps > MAX_GAPS or len(gap) > MAX_GAP or not _FLOAT.match(gap):
                return False
        on_cited = on_cited or (at < cited[1] and at + low > cited[0])
        start, rest, first = at + low, rest[low:], False
    return on_cited


def _squash(text: str) -> str:
    """``text`` without whitespace or intra-word hyphens: the comparison form of
    :func:`check_quote`. A hyphen between a word character and a letter goes (H6-14), since a
    real hyphen at a line break ("8B-\\nInstruct") is joined away by :func:`normalise`; a hyphen
    before a digit (a sign, even one touching a word as in "to-0.5", or a range) stays, as does a
    leading dash."""
    return _SPACE.sub("", _INNER_HYPHEN.sub("", text))


def _overlaps_cited(needle: str, texts: dict[int, str], page: int) -> bool:
    """Whether ``needle`` occurs verbatim in the cited page joined to its neighbours, overlapping
    the cited page (so a quote that starts or ends on it across a page break counts)."""
    before = texts.get(page - 1, "")
    joined = before + texts[page] + texts.get(page + 1, "")
    first = len(before)
    last = first + len(texts[page])
    start = joined.find(needle)
    while start != -1:
        if start < last and start + len(needle) > first:
            return True
        start = joined.find(needle, start + 1)
    return False


def _best(needle: str, pages: list[tuple[int, str]]) -> tuple[int | None, float]:
    """The page with the highest ratio for ``needle`` (an exact match is 1.0), and the ratio."""
    best: tuple[int | None, float] = (None, 0.0)
    for number, text in pages:
        ratio = 1.0 if needle in text else partial_ratio(needle, text)
        if ratio > best[1]:
            best = (number, ratio)
            if ratio == 1.0:
                break
    return best
