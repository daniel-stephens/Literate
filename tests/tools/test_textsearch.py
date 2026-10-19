"""Tokeniser and BM25 ranking (issue H0-6b)."""

from literate.tools.textsearch import Document, rank, snippet, tokenize


def test_tokenize() -> None:
    assert tokenize("The Long-Context Benchmark evaluates LLMs, 2024!") == [
        "long",
        "context",
        "benchmark",
        "evaluates",
        "llms",
        "2024",
    ]
    assert tokenize("a I x") == []  # stopwords and one-character tokens are dropped
    assert tokenize("") == []
    # Unicode letters are kept whole; underscores and punctuation split
    assert tokenize("Schrödinger's naïve café_model") == ["schrödinger", "naïve", "café", "model"]
    # NFKC: PDF ligatures and decomposed accents match their plain forms
    assert tokenize("\ufb01ne-tuning e\ufb00ort") == ["fine", "tuning", "effort"]
    assert tokenize("cafe\u0301") == tokenize("café") == ["café"]
    assert snippet("the \ufb01ne print", ["fine"], 100) == "the fine print"


DOCS = [
    Document("p1", 1, "Large language models are evaluated on long documents."),
    Document("p1", 2, "Multi-step reasoning over narratives; reasoning chains are scored."),
    Document("p2", 1, "Reasoning reasoning reasoning: a benchmark for reasoning over long inputs."),
    Document("p2", 2, "Unrelated page about citation formats."),
]


def test_bm25_scores() -> None:
    hits = rank("reasoning", DOCS, limit=10)
    assert [(h.paper_id, h.page) for h in hits] == [("p2", 1), ("p1", 2)]  # tf wins, saturating
    assert hits[0].score > hits[1].score > 0
    # a rarer term outranks a common one: "narratives" appears once, "long" twice
    hits = rank("narratives long", DOCS, limit=10)
    assert (hits[0].paper_id, hits[0].page) == ("p1", 2)
    # pages sharing no term are not returned; limit is honoured
    assert all(h.page != 2 or h.paper_id != "p2" for h in rank("reasoning long", DOCS, limit=10))
    assert len(rank("reasoning long", DOCS, limit=1)) == 1
    # empty, stopword-only and no-match queries return nothing
    assert rank("", DOCS, limit=5) == []
    assert rank("the and of", DOCS, limit=5) == []
    assert rank("quantum", DOCS, limit=5) == []
    assert rank("reasoning", [], limit=5) == []
    assert rank("reasoning", DOCS, limit=0) == []


def test_ranking_is_deterministic_with_ties() -> None:
    docs = [
        Document("b", 1, "citation formats"),
        Document("a", 2, "citation formats"),
        Document("a", 1, "citation formats"),
    ]
    hits = rank("citation", docs, limit=10)
    assert [(h.paper_id, h.page) for h in hits] == [("a", 1), ("a", 2), ("b", 1)]
    assert len({h.score for h in hits}) == 1


def test_snippet() -> None:
    text = "x " * 200 + "the KEYWORD here " + "y " * 200
    piece = snippet(text, ["keyword"], 60)
    assert "KEYWORD" in piece and len(piece) <= 62 and piece.startswith("…") and piece.endswith("…")
    assert snippet("short   text\nhere", ["text"], 100) == "short text here"
    assert snippet("no match in this " * 10, ["zzz"], 20) == "no match in this no "
    # whole tokens only: "long" inside "belonging" does not count
    text = "belonging " * 30 + "a LONG document " + "z " * 30
    piece = snippet(text, ["long"], 40)
    assert "LONG" in piece
    # the first term in the list wins: rank() passes the most informative term first
    text = "common " * 40 + "RARE word " + "common " * 40
    assert "RARE" in snippet(text, ["rare", "common"], 30)
    assert "RARE" not in snippet(text, ["common", "rare"], 30)


def test_snippet_is_centred_on_the_most_informative_term() -> None:
    docs = [
        Document("p", 1, "long " * 50 + "the NARRATIVES study " + "long " * 50),
        Document("p", 2, "long long long"),
        Document("p", 3, "long and longer"),
    ]
    hit = next(h for h in rank("long narratives", docs, limit=10) if h.page == 1)
    assert "NARRATIVES" in hit.snippet  # rarer than "long", so the snippet centres on it
