"""Lexical search over page text: a tokeniser and BM25 ranking (SPEC §3.5 ``search_paper_text``).

Pages are the documents. No embeddings and no dependency in v0: BM25 is enough to send an agent to
the right page of a paper, and the ranking is deterministic, which the eval needs. The interface
(:func:`rank`) leaves room for an embedding ranker later.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

_TOKEN = re.compile(r"[^\W_]+")  # Unicode letters and digits: Schrödinger stays one token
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
    """Lowercase word tokens of ``text`` (Unicode letters and digits), minus one-character tokens
    and stopwords.

    The text is NFKC-normalised first, so the ligatures PDF extraction emits (``ﬁ`` → ``fi``) and
    decomposed accents (NFD ``café``) tokenise the same as their plain forms.
    """
    text = unicodedata.normalize("NFKC", text)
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
    returns no hits. Each hit's snippet is centred on the page's most informative matching term
    (highest idf among the query terms present on that page).
    """
    terms = tokenize(query)
    if not terms or not documents or limit <= 0:
        return []
    counted = [Counter(tokenize(d.text)) for d in documents]
    lengths = [sum(c.values()) for c in counted]
    n = len(documents)
    avg_len = sum(lengths) / n or 1.0
    unique_terms = set(terms)
    df = Counter(term for counts in counted for term in unique_terms if term in counts)
    idf = {term: math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5)) for term in unique_terms}
    hits: list[Hit] = []
    for document, counts, length in zip(documents, counted, lengths, strict=True):
        score = 0.0
        for term in terms:  # repeated query terms count more, as in standard BM25
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            norm = tf + K1 * (1 - B + B * length / avg_len)
            score += idf[term] * tf * (K1 + 1) / norm
        if score > 0:
            present = sorted((t for t in unique_terms if t in counts), key=lambda t: (-idf[t], t))
            hits.append(
                Hit(
                    document.paper_id,
                    document.page,
                    score,
                    snippet(document.text, present, snippet_chars),
                )
            )
    hits.sort(key=lambda h: (-h.score, h.paper_id, h.page))
    return hits[:limit]


def snippet(text: str, terms: list[str], chars: int) -> str:
    """About ``chars`` characters of ``text`` around the first of ``terms`` that occurs as a whole
    token (so ``long`` is not found inside ``belonging``), whitespace collapsed.

    ``terms`` is in order of preference: :func:`rank` passes the page's matching query terms,
    most informative first. With no whole-token match the start of the text is returned.
    """
    flat = " ".join(unicodedata.normalize("NFKC", text).split())
    lowered = flat.lower()
    centre = -1
    for term in terms:
        match = re.search(rf"(?<![^\W_]){re.escape(term)}(?![^\W_])", lowered)
        if match:
            centre = match.start()
            break
    if centre < 0 or len(flat) <= chars:
        return flat[:chars]
    start = max(0, centre - chars // 3)
    end = min(len(flat), start + chars)
    start = max(0, end - chars)
    piece = flat[start:end]
    return ("…" if start > 0 else "") + piece + ("…" if end < len(flat) else "")
