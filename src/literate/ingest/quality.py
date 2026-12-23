"""Whether a PDF's text was read well (SPEC §7, H13-11).

A PDF can open and give text that is not the paper: some pages are scanned images, a font has no
character map (the text comes out as ``(cid:12)`` or replacement characters), or the spaces are
lost and the words run together. The agents screen and answer from this text and the quote check
compares against it, so a person should know before trusting either. :func:`text_problems` reads
the page map and says what is wrong, in plain sentences; no problems means the text looks like
running text. It never changes the text and never refuses a paper.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from statistics import median

from literate.core.models import PageText

MIN_PAGE_CHARS = 20
"""A page with fewer characters than this (spaces aside) counts as having no text."""
MAX_EMPTY_SHARE = 0.3
"""More than this share of pages without text: part of the paper is images."""
MIN_EMPTY_PAGES = 2
"""One page without text (a blank verso, a full-page figure, a cover) is never a problem alone."""
MAX_UNREADABLE_SHARE = 0.05
"""More than this share of words made of glyphs the PDF does not map to characters."""
LONG_WORD = 40
"""A "word" this long that is not a link is several words with their spaces lost."""
MAX_RUN_TOGETHER_SHARE = 0.05
MIN_CHARS_PER_PAGE = 200
"""For the middle page of those that have text (the median, so one full cover page does not hide
ten stamped scans); a paper's page has thousands."""
MIN_PAGES_FOR_MEDIAN = 3
"""Shorter documents (an abstract, a poster) are not judged on text per page."""

_UNREADABLE = re.compile(r"\(cid:\d+\)|\ufffd")
_LINK = re.compile(r"^\W*(https?://|www\.|doi:|10\.\d{4,9}/)", re.IGNORECASE)
_UNSPACED = re.compile(r"[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]")
"""Scripts written without spaces between words (Thai, Japanese, Chinese) or often set so
(Korean): a long run in them is not words run together."""


def text_problems(pages: Sequence[PageText], warnings: Sequence[str] = ()) -> list[str]:
    """What is wrong with the text read from a PDF, one sentence each; empty when it reads as
    text. ``warnings`` are the extraction's own (pages that failed)."""
    problems = []
    total = len(pages)
    if warnings:
        count = "1 page" if len(warnings) == 1 else f"{len(warnings)} pages"
        problems.append(f"{count} of {total} could not be read at all.")
    with_text = [page for page in pages if len("".join(page.text.split())) >= MIN_PAGE_CHARS]
    empty = total - len(with_text) - len(warnings)
    if empty >= MIN_EMPTY_PAGES and empty / total > MAX_EMPTY_SHARE:
        problems.append(f"{empty} pages have no text out of {total}: they may be scanned images.")
    words = [word for page in with_text for word in page.text.split()]
    if words:
        unreadable = sum(1 for word in words if _UNREADABLE.search(word))
        if unreadable / len(words) > MAX_UNREADABLE_SHARE:
            problems.append(
                f"{_share(unreadable, len(words))} of the words hold characters the PDF does not "
                "describe (a font without a character map)."
            )
        run_together = sum(1 for word in words if _run_together(word))
        if run_together / len(words) > MAX_RUN_TOGETHER_SHARE:
            problems.append(
                f"{_share(run_together, len(words))} of the words are {LONG_WORD} characters or "
                "longer: the spaces between words were lost."
            )
    if len(with_text) >= MIN_PAGES_FOR_MEDIAN:
        middle = round(median(len(page.text) for page in with_text))
        if middle < MIN_CHARS_PER_PAGE:
            problems.append(
                f"Half the pages with text hold {middle} characters or fewer: most of the paper "
                "may be images."
            )
    return problems


def _run_together(word: str) -> bool:
    """Whether ``word`` is several words with their spaces lost: long, and not a link, not made
    of unmapped glyphs (counted on their own) and not in a script written without spaces."""
    return (
        len(word) >= LONG_WORD
        and sum(c.isalpha() for c in word) >= LONG_WORD // 2  # not a row of dots or a form line
        and not _LINK.match(word)
        and not _UNREADABLE.search(word)
        and not _UNSPACED.search(word)
    )


def _share(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%"
