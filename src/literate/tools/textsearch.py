"""Lexical search over page text: a tokeniser and BM25 ranking (SPEC §3.5 ``search_paper_text``).

Pages are the documents. No embeddings and no dependency in v0: BM25 is enough to send an agent to
the right page of a paper, and the ranking is deterministic, which the eval needs. The interface
(:func:`rank`) leaves room for an embedding ranker later.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORD_TEXT = (
    "a an and are as at be by for from has have in is it its of on or that the this to was "
    "were which with we our their these those they than then there here not no but if into over "
    "under also can may might must should would will do does did been being such more most other "
    "some any each both all between through during before after above below up down out off very"
)
STOPWORDS: frozenset[str] = frozenset(_STOPWORD_TEXT.split(" "))
K1 = 1.5
B = 0.75


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens of ``text``, minus one-character tokens and stopwords."""
    return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1 and t not in STOPWORDS]


@dataclass(frozen=True)
class Hit:
    """One ranked page."""

    paper_id: str
    page: int
    score: float
    snippet: str


@dataclass(frozen=True)
class Document:
    """One page to index."""

    paper_id: str
    page: int
    text: str


def rank(query: str, documents: list[Document], limit: int, snippet_chars: int = 240) -> list[Hit]:
    """The ``limit`` best pages for ``query`` by BM25, ties broken by paper id then page.

    Pages that share no term with the query are not returned. An empty or all-stopword query
    returns no hits.
    """
    terms = tokenize(query)
    if not terms or not documents or limit <= 0:
        return []
    tokenized = [tokenize(d.text) for d in documents]
    n = len(documents)
    avg_len = sum(len(t) for t in tokenized) / n or 1.0
    unique_terms = set(terms)
    df = Counter(term for tokens in tokenized for term in unique_terms if term in tokens)
    idf = {term: math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5)) for term in unique_terms}
    hits: list[Hit] = []
    for document, tokens in zip(documents, tokenized, strict=True):
        counts = Counter(tokens)
        score = 0.0
        for term in terms:  # repeated query terms count more, as in standard BM25
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            norm = tf + K1 * (1 - B + B * len(tokens) / avg_len)
            score += idf[term] * tf * (K1 + 1) / norm
        if score > 0:
            hits.append(
                Hit(
                    document.paper_id,
                    document.page,
                    score,
                    snippet(document.text, terms, snippet_chars),
                )
            )
    hits.sort(key=lambda h: (-h.score, h.paper_id, h.page))
    return hits[:limit]


def snippet(text: str, terms: list[str], chars: int) -> str:
    """About ``chars`` characters of ``text`` around the first query term, whitespace collapsed."""
    flat = " ".join(text.split())
    lowered = flat.lower()
    positions = [p for p in (lowered.find(t) for t in terms) if p >= 0]
    if not positions or len(flat) <= chars:
        return flat[:chars]
    centre = min(positions)
    start = max(0, centre - chars // 3)
    end = min(len(flat), start + chars)
    start = max(0, end - chars)
    piece = flat[start:end]
    return ("…" if start > 0 else "") + piece + ("…" if end < len(flat) else "")
