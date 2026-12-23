"""Basic metadata read from a paper's own text: title, abstract, DOI, arXiv id, year (SPEC §3.7).

Heuristics only, adapted from the fallbacks in the prototype's
``documents/services/metadata_extractor.py`` (``_extract_title_fallback``,
``_extract_abstract_fallback``); the prototype's LLM extraction is not ported in v0. Anything that
cannot be found is ``None``: a missing title is better than an invented one.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from literate.core.models import PageText

MAX_ABSTRACT = 3000
MAX_TITLE = 300
SEARCH_PAGES = 2
"""Metadata is looked for on the first pages only."""

_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE)
_ARXIV = re.compile(r"arXiv:\s?(\d{4}\.\d{4,5})(v\d+)?", re.IGNORECASE)
_Y = r"(19[5-9]\d|20\d\d)"
VENUES = (
    "ACL",
    "EMNLP",
    "NAACL",
    "EACL",
    "COLING",
    "LREC",
    "COLM",
    "ICLR",
    "ICML",
    "NeurIPS",
    "AAAI",
    "IJCAI",
    "KDD",
    "SIGIR",
    "WWW",
    "CIKM",
    "WSDM",
    "CVPR",
    "ICCV",
    "ECCV",
    "CHI",
    "IEEE IV",
)
"""Venues whose name followed by a year (``ICLR 2025``) dates a paper; editable here."""
_PUBLISHED = (
    re.compile(rf"(?:©|\(c\)|copyright)\s*{_Y}\b", re.IGNORECASE),
    re.compile(rf"\b(?:{'|'.join(re.escape(v) for v in VENUES)})\s*['\u2019]?\s*{_Y}\b"),
    re.compile(
        rf"^\s*(?:in\s+)?(?:proceedings of|published (?:as|in|at)|accepted (?:at|to|by))\b"
        rf"[^\n]{{0,80}}?\b{_Y}\b",
        re.IGNORECASE | re.MULTILINE,
    ),
)
"""Markers of a paper's own date on its first page, in order of trust; the phrase markers count only
at the start of a line, and a venue marker not inside a citation (:func:`_cited`). A bare
year in running text is never used: on a first page it is usually a citation (``Chang et al.,
2024``)."""
_ET_AL = re.compile(r"et al\.?,?\s*$")
_LISTED = re.compile(r"[,;]\s*$")
_ABSTRACT = re.compile(r"^\s*abstract\s*(?:[.:\u2014\u2013-]+\s*|$)", re.IGNORECASE)
"""The abstract heading: the word alone, or followed by ``.``, ``:`` or a dash; "Abstract Meaning
Representation for Sembanking" is a title, not the heading."""
_SECTION = re.compile(
    r"^\s*((\d+|[IVX]+)\.?\s+)?(introduction|keywords|key\s*words|index terms|ccs concepts)\b",
    re.IGNORECASE,
)
_NOT_TITLE = re.compile(
    r"(arxiv:|preprint|under review|copyright|licen[cs]e|@|https?://|^\d+$|^page \d+|"
    r"^(published|accepted) (as|in|at|to|by)\b|"
    r"^(proceedings|journal|conference|vol\.|volume)\b|\b(vol\.|volume)\s*\d)",
    re.IGNORECASE,
)
"""Lines that are venue, licence, arXiv or contact lines, not a title. Venue words count only at
the start of a line or before a volume number, so "Neural Volume Rendering" stays a title."""
_NAME = re.compile(r"^[A-Z][\w.'\-]*(\s+[A-Z][\w.'\-]*){1,3}\*?\d*$")
"""One author name: two to four capitalised words (initials, hyphens, a footnote mark)."""


class PaperMetadata(BaseModel):
    """What the text says about the paper; ``None`` where it says nothing recognisable."""

    model_config = ConfigDict(frozen=True)

    title: str | None = None
    abstract: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    year: int | None = None


def extract_metadata(pages: Sequence[PageText], layout_title: str | None = None) -> PaperMetadata:
    """Read title, abstract, DOI, arXiv id and year from the first pages of a paper.

    ``layout_title`` is the title as the first page's layout marks it
    (:func:`literate.ingest.pdf.layout_title`); it is used when it can be a title
    (:func:`_usable`), and the text is searched otherwise."""
    head = [p.text for p in pages[:SEARCH_PAGES]]
    first = head[0] if head else ""
    text = "\n".join(head)
    arxiv = _ARXIV.search(text)
    arxiv_id = arxiv.group(1) if arxiv else None
    return PaperMetadata(
        title=_usable(layout_title) or _title(first),
        abstract=_abstract(text),
        doi=_doi(text),
        arxiv_id=arxiv_id,
        year=_year(first, arxiv_id),
    )


def _usable(layout_title: str | None) -> str | None:
    """``layout_title`` when it reads as a title: several words of a sensible length, not an
    arXiv, venue or contact line and not a list of names (large type is sometimes a running head
    or the authors). ``None`` otherwise."""
    title = " ".join((layout_title or "").split())
    if (
        len(title) < 10
        or len(title.split()) < 2
        or _NOT_TITLE.search(title)
        or _is_author_line(title)
        or _ABSTRACT.match(title)
    ):
        return None
    return title[:MAX_TITLE]


def _title(first_page: str) -> str | None:
    lines = [line.strip() for line in first_page.splitlines()]
    for index, line in enumerate(lines):
        if _ABSTRACT.match(line):
            return None  # reached the abstract without a title: better none than an invented one
        if (
            len(line) < 10
            or len(line.split()) < 3
            or _NOT_TITLE.search(line)
            or _is_author_line(line)
        ):
            continue
        title = line
        follow = lines[index + 1] if index + 1 < len(lines) else ""
        # a title wrapped onto a second line: no comma (author lists have them), no digits
        if (
            not title.endswith((".", ":", "?"))
            and len(follow.split()) >= 2
            and not re.search(r"[,@\d]", follow)
            and not _ABSTRACT.match(follow)
            and not _NOT_TITLE.search(follow)
            and follow[:1].isupper()
        ):
            title = f"{title} {follow}"
        return title[:MAX_TITLE]
    return None


def _is_author_line(line: str) -> bool:
    """A comma- or "and"-separated list of names, such as ``Ann Author, Bob Writer``."""
    parts = [p.strip() for p in re.split(r",|\band\b|&", line) if p.strip()]
    return len(parts) >= 2 and all(_NAME.match(p) for p in parts)


def _abstract(text: str) -> str | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _ABSTRACT.match(line)
        if not match:
            continue
        body: list[str] = []
        rest = line[match.end() :].strip()
        if rest:
            body.append(rest)
        for following in lines[index + 1 :]:
            if _SECTION.match(following):
                break
            body.append(following.strip())
        joined = _join_lines(body)
        return joined[:MAX_ABSTRACT] or None
    return None


def _join_lines(lines: list[str]) -> str:
    out = ""
    for line in lines:
        if not line:
            continue
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line  # a word hyphenated across the line break
        else:
            out = f"{out} {line}" if out else line
    return out


def _doi(text: str) -> str | None:
    match = _DOI.search(text)
    return match.group(1).rstrip(".,;)]}") if match else None


def _cited(before: str, after: str) -> bool:
    """Whether a venue marker between ``before`` and ``after`` on its line is part of a citation:
    right after ``et al.``, or after a comma or semicolon inside parentheses (``(Liu et al., ACL
    2023; Kim, EMNLP 2021)``), including parentheses opened on an earlier line and closed on this
    one. A header such as ``Vancouver, Canada, NeurIPS 2024`` is not."""
    if _ET_AL.search(before):
        return True
    opened = before.rfind("(") > before.rfind(")")
    closes = after.find(")") >= 0 and (after.find("(") < 0 or after.find(")") < after.find("("))
    return (opened or (closes and "(" not in before)) and bool(_LISTED.search(before))


def _year(first_page: str, arxiv_id: str | None) -> int | None:
    """The paper's own year: its arXiv id, else the first marker of :data:`_PUBLISHED` that
    matches; ``None`` when the page gives neither (or only a year after next year)."""
    if arxiv_id:  # yymm.nnnnn: the submission month is reliable
        return 2000 + int(arxiv_id[:2])
    latest = datetime.now(UTC).year + 1
    for marker in _PUBLISHED:
        for match in marker.finditer(first_page):
            line_start = first_page.rfind("\n", 0, match.start()) + 1
            line_end = first_page.find("\n", match.end())
            before = first_page[line_start : match.start()]
            after = first_page[match.end() : None if line_end < 0 else line_end]
            if marker is _PUBLISHED[1] and _cited(before, after):
                continue  # a cited paper's venue, not this paper's
            year = int(match.group(match.lastindex or 1))
            if year <= latest:
                return year
    return None
