"""Quote and claim checks made when the report is written (SPEC §7, H13-10).

Two questions a reader of the report should not have to take on trust:

* **Is every quote in its paper?** Each found answer of a cited paper carries a quote and a page.
  The quote is looked for again in the paper's stored page text (:func:`~literate.core.quotes.
  check_quote`), whatever was recorded when the answer was made: an answer can be older than the
  text it is checked against.
* **Does every citation rest on a quote?** A theme or contradiction cites papers for one protocol
  question. For a question asked of each paper, the cited paper must have a found answer to *that*
  question whose quote is in the paper. For a question answered across the papers, and for every
  paper named in the prose (whether or not a theme cites it too), any such answer of the paper
  counts.

No model is called, so this shows whether the words are in the paper, not whether the finding
reads them rightly. Nothing is refused: :func:`checks_section` writes the result into the report
with every failure listed, and the person decides.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict

from literate.core.answers import FAILED_CHECKS, FinalAnswer
from literate.core.models import QuoteCheck
from literate.core.protocol import Protocol
from literate.core.quotes import check_quote
from literate.core.store import UnknownRecordError
from literate.core.store_api import Store
from literate.core.synthesis import Synthesis, prose_citations

QuoteStatus = QuoteCheck | Literal["no_text"]
"""A quote check's result, or ``no_text`` when the paper has no page text to check against."""
ClaimStatus = Literal["supported", "quote_failed", "not_reported", "not_answered"]
MAX_LABEL = 80
"""Most characters of a theme's name or a contradiction's text shown to say which claim."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class CheckedQuote(_Frozen):
    """One quote of a cited paper and whether it is in the paper's text now."""

    paper_id: str
    question_id: str
    page: int
    quote: str
    status: QuoteStatus
    found_page: int | None = None
    """Where it was found, when not on ``page`` (``wrong_page``)."""

    @property
    def failed(self) -> bool:
        """Not in the text, on another page, or there is no text."""
        return self.status in FAILED_CHECKS or self.status == "no_text"


class CheckedCitation(_Frozen):
    """One paper cited by one claim, and whether a checked quote stands behind it."""

    question_id: str | None
    """The protocol question of the theme or contradiction; ``None`` for the prose."""
    kind: Literal["theme", "contradiction", "prose"]
    label: str
    """The theme's name or the start of the contradiction; empty for the prose."""
    paper_id: str
    scope: Literal["question", "any"]
    """``question``: checked against the paper's answer to ``question_id`` (a question asked of
    each paper). ``any``: any answer of the paper counts (an across-the-papers question, or the
    prose)."""
    status: ClaimStatus
    """``supported``: a found answer whose quote is in the paper. ``quote_failed``: found answers,
    none with a quote that is. ``not_reported``: the answer says the paper does not report it
    (for ``any``: no found answer at all). ``not_answered``: the question has no answer for the
    paper."""


class ReportChecks(_Frozen):
    """What the checks found for one report."""

    quotes: tuple[CheckedQuote, ...]
    citations: tuple[CheckedCitation, ...]

    @property
    def failed_quotes(self) -> tuple[CheckedQuote, ...]:
        """The quotes that are not where they are said to be."""
        return tuple(q for q in self.quotes if q.failed)

    @property
    def untraced(self) -> tuple[CheckedCitation, ...]:
        """The citations with no checked quote behind them."""
        return tuple(c for c in self.citations if c.status != "supported")

    def status_of(self, paper_id: str, question_id: str) -> QuoteStatus | None:
        """This check's result for one answer's quote; ``None`` when it has no quote."""
        for quote in self.quotes:
            if (quote.paper_id, quote.question_id) == (paper_id, question_id):
                return quote.status
        return None


def check_report(
    synthesis: Synthesis,
    store: Store,
    protocol: Protocol,
    answers: Mapping[str, Mapping[str, FinalAnswer]],
    cited: list[str],
    included: list[str],
) -> ReportChecks:
    """Check every quote of the ``cited`` papers and every citation of ``synthesis``.

    ``answers`` are the final answers (:func:`~literate.core.answers.final_answers`), ``cited``
    the papers the report cites and ``included`` the included papers, as the report has them.
    """
    quotes: list[CheckedQuote] = []
    extract = [q.id for q in protocol.extract_questions]
    for paper_id in cited:
        try:
            pages = store.read_pages(paper_id)
        except UnknownRecordError:
            pages = []
        for question_id in extract:
            final = answers.get(paper_id, {}).get(question_id)
            if final is None or not final.answer.found:
                continue
            answer = final.answer
            quote, page = answer.quote or "", answer.page or 1
            if not any(p.text.strip() for p in pages):
                quotes.append(
                    CheckedQuote(
                        paper_id=paper_id,
                        question_id=question_id,
                        page=page,
                        quote=quote,
                        status="no_text",
                    )
                )
                continue
            result = check_quote(quote, pages, page)
            quotes.append(
                CheckedQuote(
                    paper_id=paper_id,
                    question_id=question_id,
                    page=page,
                    quote=quote,
                    status=result.check,
                    found_page=result.page if result.check == "wrong_page" else None,
                )
            )
    by_paper: dict[str, dict[str, CheckedQuote]] = {}
    for checked in quotes:
        by_paper.setdefault(checked.paper_id, {})[checked.question_id] = checked

    def trace(paper_id: str, question_id: str | None) -> tuple[str, ClaimStatus]:
        found = by_paper.get(paper_id, {})
        if question_id in extract:
            checked = found.get(question_id or "")
            if checked is not None:
                return "question", "quote_failed" if checked.failed else "supported"
            answered = question_id in answers.get(paper_id, {})
            return "question", "not_reported" if answered else "not_answered"
        # an across-the-papers question, or the prose: any quote of the paper
        if not found:
            return "any", "not_reported"
        passed = any(not q.failed for q in found.values())
        return "any", "supported" if passed else "quote_failed"

    citations: list[CheckedCitation] = []
    for item in synthesis.questions:
        claims = [("theme", t.name, t.papers) for t in item.themes]
        claims += [("contradiction", c.description, c.papers) for c in item.contradictions]
        for kind, label, papers in claims:
            for paper_id in papers:
                scope, status = trace(paper_id, item.question_id)
                citations.append(
                    CheckedCitation(
                        question_id=item.question_id,
                        kind=kind,  # type: ignore[arg-type]
                        label=_label(label),
                        paper_id=paper_id,
                        scope=scope,  # type: ignore[arg-type]
                        status=status,
                    )
                )
    for paper_id in prose_citations(synthesis, included):
        citations.append(
            CheckedCitation(
                question_id=None,
                kind="prose",
                label="",
                paper_id=paper_id,
                scope="any",
                status=trace(paper_id, None)[1],
            )
        )
    return ReportChecks(quotes=tuple(quotes), citations=tuple(citations))


def checks_section(
    checks: ReportChecks,
    keys: Mapping[str, str],
    prose: Callable[[str], str],
    plain: Callable[[str], str],
) -> list[str]:
    """The report's "Quote and claim checks" section as Markdown lines: what was checked, the
    counts, then every failure, or a sentence saying there is none. ``keys`` are the papers'
    citation keys. Agent text is made safe as the findings make it: a contradiction's text with
    ``prose`` (plain, one line, paper ids as ``[key]``), a theme's name with ``plain`` (the same
    without the keys), so a claim reads here as it does above."""
    quotes, citations = checks.quotes, checks.citations
    exact = sum(1 for q in quotes if q.status == "exact")
    fuzzy = sum(1 for q in quotes if q.status == "fuzzy")
    failed, untraced = checks.failed_quotes, checks.untraced
    lines = [
        "",
        "## Quote and claim checks",
        "",
        "When this report was written, every quote in the evidence below was looked for again in "
        "its paper's text, and every paper a finding cites was checked for a quote that backs it. "
        "The checks are automatic: they show whether the words are in the paper, not whether a "
        "finding reads them rightly.",
        "",
        f"- Quotes: {len(quotes)} checked; {exact} found word for word, {fuzzy} found with small "
        f"differences, {len(failed)} not found where cited.",
        f"- Citations: {len(citations)} checked; {len(citations) - len(untraced)} rest on a "
        f"quote that was found, {len(untraced)} {'does' if len(untraced) == 1 else 'do'} not.",
    ]
    if not failed and not untraced:
        lines += ["", "No failures were found."]
    if failed:
        lines += ["", "### Quotes not found where cited", ""]
        lines += [
            f"- [{keys[q.paper_id]}] {q.question_id}, p. {q.page}: {_quote_reason(q)}"
            for q in failed
        ]
    if untraced:
        lines += ["", "### Citations without a quote that was found", ""]
        lines += [
            f"- {_where(c, prose, plain)}: [{keys[c.paper_id]}] {_citation_reason(c)}"
            for c in untraced
        ]
    return lines


def _quote_reason(quote: CheckedQuote) -> str:
    if quote.status == "no_text":
        return "the paper has no text to check the quote against."
    if quote.status == "wrong_page":
        return f"the quote is on page {quote.found_page}, not on the page cited."
    return "the quote is not in the paper's text."


def _where(
    citation: CheckedCitation, prose: Callable[[str], str], plain: Callable[[str], str]
) -> str:
    if citation.kind == "prose":
        return "Named in the text"
    label = plain(citation.label) if citation.kind == "theme" else prose(citation.label)
    return f'{citation.question_id}, {citation.kind} "{label}"'


def _citation_reason(citation: CheckedCitation) -> str:
    if citation.scope == "any":  # an across-the-papers question or the prose: no one answer
        if citation.status == "quote_failed":
            return "has answers, but none of their quotes was found where cited."
        return "has no answer with a quote to any question."
    question = citation.question_id
    if citation.status == "quote_failed":
        return f"has an answer to {question}, but its quote was not found where cited."
    if citation.status == "not_answered":
        return f"has no answer to {question}."
    return f"answers {question} as not reported, so no quote backs the citation."


def _label(text: str) -> str:
    """The raw text of a claim, on one line and cut to :data:`MAX_LABEL`; escaped when rendered
    (cutting first, so an entity is never cut in half)."""
    plain = " ".join(text.split()).replace('"', "'")
    return plain if len(plain) <= MAX_LABEL else plain[: MAX_LABEL - 1].rstrip() + "…"
