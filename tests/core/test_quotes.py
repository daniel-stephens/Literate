"""The quote check (SPEC §3.8, issue H4-1a)."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from literate.core.models import PageText
from literate.core.quotes import (
    FUZZY_RATIO,
    check_quote,
    normalise,
    partial_ratio,
    quote_parts,
)

LIGATURE_FI = chr(0xFB01)
SOFT_HYPHEN = chr(0x00AD)
LEFT, RIGHT = chr(0x201C), chr(0x201D)
EN_DASH = chr(0x2013)

PAGES = [
    PageText(
        page=1, text="Introduction. We study how large language models reason over long inputs."
    ),
    PageText(
        page=2,
        text=f"The bench{LIGATURE_FI}nal suite evalu-\nates multi-step reasoning on "
        f"{LEFT}needle{RIGHT} tasks {EN_DASH} up to 128k tokens. The results show a steady",
    ),
    PageText(page=3, text="decline in accuracy as the context grows longer than 32k tokens."),
    PageText(page=4, text="Related work covers retrieval-augmented generation in depth."),
    PageText(page=5, text="We release the code and the data under an open licence."),
]


def test_normalise() -> None:
    assert normalise(f"  the {LIGATURE_FI}nal\n\tsuite ") == "the final suite"
    assert normalise("evalu-\n  ates and long-context") == "evaluates and long-context"
    assert normalise(f"de{SOFT_HYPHEN}cline") == "decline"
    assert normalise(f"evalu{SOFT_HYPHEN}\nates") == "evaluates"  # a discretionary line break
    assert normalise(f"{LEFT}needle{RIGHT} {EN_DASH} it{chr(0x2019)}s") == '"needle" - it\'s'
    assert normalise("Case Kept") == "Case Kept"


@pytest.mark.parametrize(
    ("needle", "haystack", "low", "high"),
    [
        ("abc", "abc", 1.0, 1.0),  # identical: compared whole
        ("abcdef", "xxabcdefyy", 1.0, 1.0),  # contained
        ("multi-step reasoning", "it measures multi-step reasonin on tasks", 0.9, 0.99),  # one typo
        ("completely different words", "nothing alike at all here, sorry", 0.0, 0.5),
        ("a longer needle than the hay", "short hay", 0.0, 0.6),  # compared whole
        ("", "anything", 0.0, 0.0),
    ],
)
def test_partial_ratio(needle: str, haystack: str, low: float, high: float) -> None:
    assert low <= partial_ratio(needle, haystack) <= high


@pytest.mark.parametrize(
    ("quote", "page", "check", "found"),
    [
        # exact on the cited page, through ligature, hyphenation, curly quotes and dashes
        (
            'The benchfinal suite evaluates multi-step reasoning on "needle" tasks - up to',
            2,
            "exact",
            2,
        ),
        ("We study how large language models reason", 1, "exact", 1),
        # running across the break from the cited page into the next
        ("The results show a steady decline in accuracy", 2, "exact", 2),
        # across the break, cited at the page where it ends
        ("The results show a steady decline in accuracy as the context", 3, "exact", 3),
        # across the break with one slip, cited at either page
        ("The results show a steady decline in acuracy as the context grows", 2, "fuzzy", 2),
        ("The results show a steady decline in acuracy as the context grows", 3, "fuzzy", 3),
        # one slip on the cited page
        ("We study how large language model reason over long inputs", 1, "fuzzy", 1),
        # cited one page off: an exact match next door is fuzzy, not wrong_page
        ("decline in accuracy as the context grows", 2, "fuzzy", 3),
        ("decline in accuracy as the context grows", 4, "fuzzy", 3),
        # two or more pages away
        ("We release the code and the data under an open licence.", 1, "wrong_page", 5),
        ("Related work covers retrieval-augmented generation", 1, "wrong_page", 4),
        # cited page outside the paper, but the quote is there
        ("We release the code and the data", 9, "wrong_page", 5),
        # not there at all
        ("Transformers were introduced in 2017 by Vaswani and colleagues.", 2, "not_found", None),
        ("   ", 1, "not_found", None),
        ("We study", 9, "wrong_page", 1),
    ],
)
def test_check_quote(quote: str, page: int, check: str, found: int | None) -> None:
    result = check_quote(quote, PAGES, page)
    assert (result.check, result.page) == (check, found)
    if check == "not_found":
        assert result.ratio < FUZZY_RATIO
    else:
        assert result.ratio >= FUZZY_RATIO


def test_a_paper_without_text_finds_nothing() -> None:
    assert check_quote("anything", [], 1).check == "not_found"
    assert check_quote("anything", [PageText(page=1, text="  ")], 1).check == "not_found"


def test_a_long_paper_is_checked_quickly() -> None:
    rng = random.Random(7)
    words = [
        "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(2, 9)))
        for _ in range(600)
    ]

    def page_text() -> str:
        text = ""
        while len(text) < 3000:
            text += rng.choice(words) + " "
        return text

    pages = [PageText(page=n, text=page_text()) for n in range(1, 21)]
    quote = "this sentence was never written anywhere in the paper at all, not even once"
    started = time.perf_counter()
    result = check_quote(quote, pages, 10)
    assert time.perf_counter() - started < 5.0  # about 0.5 s locally; catches a blow-up
    assert result.check == "not_found"
    found = check_quote(pages[14].text[100:300], pages, 3)
    assert (found.check, found.page) == ("wrong_page", 15)


ELLIPSIS = chr(0x2026)


@pytest.mark.parametrize(
    "quote",
    [
        "...We study how large language models reason",
        "... We study how large language models reason",
        "We study how large language models reason...",
        f"{ELLIPSIS}We study how large language models reason over long inputs{ELLIPSIS}",
        f"{ELLIPSIS} We study how large language models reason {ELLIPSIS}",
        "......We study how large language models reason ...",
    ],
)
def test_a_framing_ellipsis_is_not_part_of_the_quote(quote: str) -> None:
    result = check_quote(quote, PAGES, 1)
    assert (result.check, result.page) == ("exact", 1)


def test_an_elided_quote_is_checked_fragment_by_fragment() -> None:
    # every fragment verbatim on the cited page: exact
    whole = check_quote("We study how large language models ... reason over long inputs", PAGES, 1)
    assert (whole.check, whole.page) == ("exact", 1)
    # fragments one page either side of the cited page: the weakest is fuzzy
    near = "We study how large language models reason ... decline in accuracy as the context"
    result = check_quote(near, PAGES, 2)
    fragments = ["We study how large language models reason", "decline in accuracy as the context"]
    ratios = [check_quote(f, PAGES, 2).ratio for f in fragments]
    assert result.check == "fuzzy" and result.page in (1, 3) and result.ratio == min(ratios)
    # a fragment two pages away: the weakest is wrong_page
    assert check_quote(near, PAGES, 1).check == "wrong_page"
    # a fragment found nowhere: not_found, whatever the others are
    made_up = "We study how large language models reason ... transformers were invented in 1999"
    assert check_quote(made_up, PAGES, 1).check == "not_found"
    # spaced dots split too, and a short fragment is ignored
    spaced = "We study how . . . large language models reason over long inputs"
    assert check_quote(spaced, PAGES, 1).check == "exact"


def test_a_short_fragment_must_be_on_the_page() -> None:
    pages = [PageText(page=1, text="With the long prompt, then the model achieves 71% accuracy.")]
    honest = check_quote("then the model achieves ... 71% accuracy", pages, 1)
    assert honest.check == "exact"
    made_up = check_quote("then the model achieves ... 99% accuracy", pages, 1)
    assert made_up.check == "not_found"


def test_a_verbatim_quote_with_dots_stays_exact() -> None:
    pages = [PageText(page=1, text="The inputs are x1, ..., xn and the outputs y1, ..., ym.")]
    assert check_quote("x1, ..., xn and the outputs y1, ..., ym", pages, 1).check == "exact"


def test_an_elision_of_short_fragments_only_is_not_found() -> None:
    assert check_quote("We study ... language ... inputs", PAGES, 1).check == "not_found"


DOTTED = [
    PageText(page=1, text="Contents\nIntroduction . . . . . . . . 3\nMethods ... 7\nWait... what?"),
    PageText(page=2, text="It ends here. Then, a comma."),
]


@pytest.mark.parametrize(
    "quote",
    [
        "...",
        ELLIPSIS,
        f" {ELLIPSIS} ... ",
        ". . .",
        "....",
        f"{ELLIPSIS}.",
        f"{ELLIPSIS},",
        ". , .",
    ],
)
@pytest.mark.parametrize("page", [1, 2])
def test_a_quote_without_words_is_not_found(quote: str, page: int) -> None:
    # the pages hold ".", ",", "..." and dot leaders, so only the word check stops a match
    result = check_quote(quote, DOTTED, page)
    assert (result.check, result.page) == ("not_found", None)


def test_spaced_dots_frame_a_quote_too() -> None:
    result = check_quote(". . . It ends here. . . .", DOTTED, 2)
    assert (result.check, result.page) == ("exact", 2)


SQUEEZED = [
    PageText(page=1, text="Abstract. A benchmark for narratives."),
    PageText(
        page=2, text="Ofthe39plausibleandavailablebenchmarks, few test\nlong-range reasoning."
    ),
    PageText(page=3, text="Methods are described below."),
    PageText(page=4, text="Appendix."),
    PageText(page=5, text="Results follow."),
]


@pytest.mark.parametrize(
    ("quote", "page", "check", "found"),
    [
        # spaces the extraction dropped
        ("Of the 39 plausible and available benchmarks, few test long-range", 2, "exact", 2),
        # spaces the model added
        ("A bench mark for narratives.", 1, "exact", 1),
        # one page off is still fuzzy, two or more is wrong_page
        ("Of the 39 plausible and available benchmarks", 3, "fuzzy", 2),
        ("Of the 39 plausible and available benchmarks", 5, "wrong_page", 2),
        # across a page break with no space between the pages
        ("long-range reasoning. Methods are described", 2, "exact", 2),
    ],
)
def test_spaces_do_not_matter(quote: str, page: int, check: str, found: int) -> None:
    result = check_quote(quote, SQUEEZED, page)
    assert (result.check, result.page) == (check, found)


HYPHENS = [
    PageText(
        page=1, text="We use the 8B-\nInstruct and 70B-Instruct variants for multi-\nstep tasks."
    ),
    PageText(page=2, text="The score fell to -0.5 on the hard split."),
    PageText(page=3, text="The score rose to 0.5 on the easy split."),
    PageText(page=4, text="Accuracy fell to-0.5 points; see ranges 3-5 and (Δ-0.05) here."),
]


@pytest.mark.parametrize(
    "quote",
    [
        "We use the 8B-Instruct and 70B-Instruct variants",
        "We use the 8BInstruct and 70BInstruct variants",
        "variants for multi-step tasks",
        "variants for multistep tasks",
    ],
)
def test_an_intra_word_hyphen_does_not_matter(quote: str) -> None:
    assert check_quote(quote, HYPHENS, 1).check == "exact"


def test_a_sign_still_matters() -> None:
    assert check_quote("The score fell to 0.5 on the hard split.", HYPHENS, 2).check != "exact"
    assert check_quote("The score rose to -0.5 on the easy split.", HYPHENS, 3).check != "exact"
    assert check_quote("The score fell to -0.5 on the hard split.", HYPHENS, 2).check == "exact"


def test_a_sign_touching_a_word_is_kept() -> None:
    # extraction dropped the space before the minus: the sign must still count
    assert check_quote("Accuracy fell to 0.5 points", HYPHENS, 4).check != "exact"
    assert check_quote("Accuracy fell to -0.5 points", HYPHENS, 4).check == "exact"
    assert check_quote("see ranges 35 and (Δ-0.05) here", HYPHENS, 4).check != "exact"
    assert check_quote("see ranges 3-5 and (Δ0.05) here", HYPHENS, 4).check != "exact"
    assert check_quote("see ranges 3-5 and (Δ-0.05) here", HYPHENS, 4).check == "exact"


CAPTIONED = [
    PageText(
        page=1,
        text=(
            "Several large benchmarks contain a lot of narrative content in this way. For\n"
            "Figure 1: The twelve primary narrative features of the taxonomy.\n"
            "example, we estimate approximately 1 in 7 BIG-bench questions contains a story.\n"
            "Accuracy was 71% on the hard split."
        ),
    ),
    PageText(page=2, text="Unrelated text on the next page."),
]
QUOTED = (
    "Several large benchmarks contain a lot of narrative content in this way. For example, we "
    "estimate approximately 1 in 7 BIG-bench questions contains a story."
)


def test_a_quote_around_a_caption_is_fuzzy_on_the_cited_page() -> None:
    result = check_quote(QUOTED, CAPTIONED, 1)
    assert (result.check, result.page) == ("fuzzy", 1)


@pytest.mark.parametrize(
    "quote",
    [
        # the pieces out of order
        "example, we estimate approximately 1 in 7 BIG-bench questions contains a story. "
        "Several large benchmarks contain a lot of narrative content in this way. For",
        # assembled from many short scraps
        "Several large benchmarks the twelve primary approximately 1 in 7 hard split",
        # a long verbatim piece, then a made-up short tail
        "Several large benchmarks contain a lot of narrative content in 90% of cases",
    ],
)
def test_out_of_order_short_or_scattered_pieces_are_not_found(quote: str) -> None:
    assert check_quote(quote, CAPTIONED, 1).check == "not_found"


def test_too_many_gaps_are_not_matched() -> None:
    from literate.core.quotes import MAX_GAPS, MIN_PIECE

    rng = random.Random(9)
    words = [
        "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(MIN_PIECE + 5))
        for _ in range(MAX_GAPS + 3)
    ]
    filler = ["".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(60)) for _ in words]
    captions = [f"Figure {n}: {f}" for n, f in enumerate(filler)]  # each gap starts like a float
    page = [
        PageText(page=1, text=" ".join(w + " " + c for w, c in zip(words, captions, strict=True)))
    ]
    within = "".join(words[: MAX_GAPS + 1])
    assert check_quote(within, page, 1).check == "fuzzy"
    beyond = "".join(words[: MAX_GAPS + 2])
    assert check_quote(beyond, page, 1).check == "not_found"


NEGATED = [
    PageText(
        page=1,
        text=(
            "In our tests the proposed retrieval method does not, contrary to what earlier "
            "small-scale studies had suggested, outperform the dense baseline on any benchmark."
        ),
    ),
]


def test_a_gap_cannot_drop_words_that_are_not_a_float() -> None:
    quote = "the proposed retrieval method does outperform the dense baseline on any benchmark."
    assert check_quote(quote, NEGATED, 1).check == "not_found"


def test_a_long_gap_is_not_matched() -> None:
    head, tail = QUOTED.split(" For example")
    caption = "Figure 1: " + "a very long caption " * 40
    pages = [PageText(page=1, text=f"{head} For {caption} example{tail}")]
    assert check_quote(QUOTED, pages, 1).check == "not_found"


def test_the_pieces_must_touch_the_cited_page() -> None:
    pages = [
        PageText(page=1, text="Nothing to quote here at all."),
        PageText(page=2, text=CAPTIONED[0].text),
        PageText(page=3, text="Nothing to quote here either."),
    ]
    assert check_quote(QUOTED, pages, 2).check == "fuzzy"  # on the cited page
    assert check_quote(QUOTED, pages, 3).check == "not_found"  # only on a neighbour


QUALIFIED = [
    PageText(
        page=1,
        text=(
            "Our method improves accuracy on 3 of the 12 benchmarks we evaluated in every setting. "
            "We release the code for every experiment. For\n1 Code is available at our site.\n"
            "example, the scores are listed. In every experiment reported here we found that "
            "tables below are not complete for each benchmark we evaluated."
        ),
    )
]


@pytest.mark.parametrize(
    "quote",
    [
        "Our method improves accuracy on benchmarks we evaluated in every setting.",
        # the only gap is prose ("tables below are not"): it does not start like a float
        "In every experiment reported here we found that complete for each benchmark we evaluated.",
    ],
)
def test_a_number_led_or_lowercase_gap_is_not_a_float(quote: str) -> None:
    assert check_quote(quote, QUALIFIED, 1).check == "not_found"


def test_a_numbered_footnote_gap_is_not_bridged() -> None:
    # a footnote number cannot be told from a number-led sentence once squashed: a person checks
    quote = "We release the code for every experiment. For example, the scores are listed."
    assert check_quote(quote, QUALIFIED, 1).check == "not_found"


def test_a_footnote_symbol_gap_is_bridged() -> None:
    pages = [
        PageText(
            page=1,
            text=(
                "We release the code for every experiment. For\n* Code is at our site.\n"
                "example, the scores are listed. See the appendix."
            ),
        )
    ]
    quote = "We release the code for every experiment. For example, the scores are listed."
    assert check_quote(quote, pages, 1).check == "fuzzy"


def test_a_number_and_capital_led_qualifier_is_not_a_footnote() -> None:
    pages = [
        PageText(
            page=1,
            text=(
                "Our method improves accuracy on 3 NLP benchmarks from the GLUE suite and two "
                "private sets we evaluated in every setting."
            ),
        )
    ]
    quote = "Our method improves accuracy on sets we evaluated in every setting."
    assert check_quote(quote, pages, 1).check == "not_found"


def test_a_dropped_number_led_sentence_is_not_bridged() -> None:
    pages = [
        PageText(
            page=1,
            text=(
                "Our results improve on all the tasks we tried. 3 Models failed to converge on the "
                "hardest split. Overall the method is robust across settings."
            ),
        )
    ]
    quote = (
        "Our results improve on all the tasks we tried. Overall the method is robust across "
        "settings."
    )
    assert check_quote(quote, pages, 1).check == "not_found"


# ---- the quotes not found in the 2026-12-25 benchmark eval (#656) ----------------------------

RECORDED = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "review" / "unfound_quotes.json").read_text()
)["quotes"]


def test_the_recorded_fixture_has_the_twelve_quotes() -> None:
    assert len(RECORDED) == 12
    assert len({(q["paper_id"], q["question_id"]) for q in RECORDED}) == 12


@pytest.mark.parametrize("row", RECORDED, ids=lambda q: f"{q['paper_id']}-{q['question_id']}")
def test_a_recorded_quote_is_still_not_found_and_its_parts_say_why(row: dict) -> None:  # type: ignore[type-arg]
    # none of the twelve is the paper's text: the model joined passages, left words out of the
    # middle or reworded. The check is not loosened for them; the parts explain each failure.
    pages = [PageText(**p) for p in row["pages"]]
    assert check_quote(row["quote"], pages, row["page"]).check == "not_found"
    parts = quote_parts(row["quote"], pages, row["page"])
    assert [
        {"check": p.check, "page": p.page, "nearest_page": p.nearest_page} for p in parts
    ] == row["parts"]
    assert any(p.check == "not_found" for p in parts)
    for part in parts:
        if part.nearest is not None:  # the nearest text is the paper's own: it checks
            assert part.check == "not_found" and part.nearest in part.text
            assert check_quote(part.nearest, pages, part.nearest_page or 0).check == "exact"


def test_quote_parts_of_found_and_unfound_parts() -> None:
    stitched = (
        "We study how large language models reason ... retrieval-augmented generation in depth "
        "... models never reason at all over anything"
    )
    first, second, third = quote_parts(stitched, PAGES, 1)
    assert (first.check, first.page, first.nearest) == ("exact", 1, None)
    assert (second.check, second.page) == ("wrong_page", 4)
    assert (third.check, third.page, third.nearest) == ("not_found", None, None)  # no long run
    # words left out of the middle: the longest run of the paper's own words, and its page
    page = [
        PageText(
            page=7, text="Accuracy falls, as Smith (2020) found, once the inputs pass 32k tokens."
        )
    ]
    (part,) = quote_parts("Accuracy falls once the inputs pass 32k tokens in every model.", page, 7)
    assert (part.check, part.nearest, part.nearest_page) == (
        "not_found",
        "once the inputs pass 32k tokens",
        7,
    )
    # equal runs on two pages: the cited page wins
    same = "alpha beta gamma delta epsilon zeta"
    twice = [PageText(page=1, text=same), PageText(page=2, text=same)]
    (part,) = quote_parts(f"{same} and then something else entirely different", twice, 2)
    assert (part.check, part.nearest, part.nearest_page) == ("not_found", same, 2)
    assert quote_parts("...", PAGES, 1) == []


def test_a_short_fragment_is_found_only_verbatim_as_the_check_has_it() -> None:
    pages = [
        PageText(page=1, text="We test long inputs in every model. Accuracy was 98%. The gain"),
        PageText(page=2, text="was small. Recall was 71% overall."),
    ]
    near_miss = "We test long inputs in every model ... Accuracy was 99%"
    assert check_quote(near_miss, pages, 1).check == "not_found"
    first, second = quote_parts(near_miss, pages, 1)
    assert first.check == "exact"
    assert (second.check, second.page) == ("not_found", None)  # 0.93 alike, and still not found
    # verbatim on the cited page, on a neighbour, and across the page break
    for short, page in (("Accuracy was 98%", 1), ("Recall was 71%", 2), ("The gain was small", 1)):
        quote = f"We test long inputs in every model ... {short}"
        assert check_quote(quote, pages, 1).check == "exact"
        _, part = quote_parts(quote, pages, 1)
        assert (part.check, part.page) == ("exact", page)
    # a short quote that is not elided is checked whole, as check_quote checks it
    (whole,) = quote_parts("Accuracy was 99%", pages, 1)
    assert whole.check == check_quote("Accuracy was 99%", pages, 1).check
