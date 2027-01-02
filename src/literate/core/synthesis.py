"""The synthesis document and the report it renders (SPEC §3.8 synthesis, rule 2).

The synthesis agent submits :func:`synthesis_output_schema` (the protocol's form of
:data:`SYNTHESIS_OUTPUT_SCHEMA`), checked during the run by :func:`synthesis_output_rules`: an
overview; per protocol question (``extract`` and ``gap`` alike), a summary, themes (each citing
the papers it rests on), gaps, and contradictions (each citing at least two papers); and an answer
to each research question (H1-9b).
:func:`synthesis_from_output` checks every question, research question and cited paper against the
protocol and the included papers. :func:`render_report` turns a :class:`Synthesis` into
``reports/report.vNNN.md``: the review question, a methods line with counts from the log, the
findings with ``[key]`` citations (the keys of ``references.bib``), grouped by research question
when the protocol has them, the quote and claim checks (:mod:`literate.core.report_checks`,
H13-10), an evidence appendix with each cited paper's answers to the extract
questions, quotes and pages, and the references.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Collection
from typing import TYPE_CHECKING, Annotated, Any

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from literate.core.answers import final_answers
from literate.core.decisions import final_decisions, included_papers
from literate.core.gates import approval_check
from literate.core.models import PaperRecord
from literate.core.prisma import recorded_sentence, reported_identification
from literate.core.protocol import MAX_RESEARCH_QUESTIONS, Protocol
from literate.core.store_api import Store
from literate.export.citations import citation_keys

if TYPE_CHECKING:
    from literate.core.report_checks import ReportChecks

MAX_TEXT = 4000
MAX_ITEMS = 30
_ERROR_CHARS = 300

Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT, pattern=r"\S")]


class SynthesisError(ValueError):
    """Agent output that is not a valid synthesis for the protocol and the included papers."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Theme(_Frozen):
    """A pattern across papers, with the papers it rests on."""

    name: Text
    description: Text
    papers: tuple[str, ...] = Field(min_length=1)


class Contradiction(_Frozen):
    """Papers that disagree, and on what."""

    description: Text
    papers: tuple[str, ...] = Field(min_length=2)


class QuestionSynthesis(_Frozen):
    """The findings for one protocol question."""

    question_id: str = Field(pattern=r"^Q[1-9]\d*$")
    summary: Text
    themes: tuple[Theme, ...] = Field(default=(), max_length=MAX_ITEMS)
    gaps: tuple[Text, ...] = Field(default=(), max_length=MAX_ITEMS)
    contradictions: tuple[Contradiction, ...] = Field(default=(), max_length=MAX_ITEMS)

    def cited(self) -> list[str]:
        """Every paper id this question's findings cite, in order, once each."""
        ids = [p for t in self.themes for p in t.papers]
        ids += [p for c in self.contradictions for p in c.papers]
        return list(dict.fromkeys(ids))


class ResearchAnswer(_Frozen):
    """The synthesis's answer to one research question, drawn from its questions' findings."""

    research_question_id: str = Field(pattern=r"^RQ[1-9]\d*$")
    answer: Text


class Synthesis(_Frozen):
    """A whole synthesis: an overview, one entry per protocol question and one answer per research
    question (none when the protocol has no research questions)."""

    overview: Text
    questions: tuple[QuestionSynthesis, ...] = Field(min_length=1)
    research_questions: tuple[ResearchAnswer, ...] = ()

    def cited(self) -> list[str]:
        """Every paper id cited anywhere, in order of first citation."""
        return list(dict.fromkeys(p for q in self.questions for p in q.cited()))


_PAPERS = {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 128}}
_TEXT = {"type": "string", "minLength": 1, "maxLength": MAX_TEXT, "pattern": r"\S"}
SYNTHESIS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "overview": _TEXT,
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 100,
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "string", "pattern": r"^Q[1-9]\d*$"},
                    "summary": _TEXT,
                    "themes": {
                        "type": "array",
                        "maxItems": MAX_ITEMS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": _TEXT,
                                "description": _TEXT,
                                "papers": {**_PAPERS, "minItems": 1},
                            },
                            "required": ["name", "description", "papers"],
                            "additionalProperties": False,
                        },
                    },
                    "gaps": {"type": "array", "maxItems": MAX_ITEMS, "items": _TEXT},
                    "contradictions": {
                        "type": "array",
                        "maxItems": MAX_ITEMS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": _TEXT,
                                "papers": {**_PAPERS, "minItems": 2},
                            },
                            "required": ["description", "papers"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["question_id", "summary"],
                "additionalProperties": False,
            },
        },
        "research_questions": {
            "type": "array",
            "maxItems": MAX_RESEARCH_QUESTIONS,
            "items": {
                "type": "object",
                "properties": {
                    "research_question_id": {"type": "string", "pattern": r"^RQ[1-9]\d*$"},
                    "answer": _TEXT,
                },
                "required": ["research_question_id", "answer"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["overview", "questions"],
    "additionalProperties": False,
}
"""The general shape of what the synthesis agent submits; a run uses
:func:`synthesis_output_schema` (with or without ``research_questions``, as the protocol has them)
and :func:`synthesis_output_rules`."""


METHODS_HEADING = "Methods"
OVERVIEW_HEADING = "Overview"
REFERENCES_HEADING = "References"
EVIDENCE_HEADING = "Evidence"
"""The report's level-2 headings the Synthesis page goes by (#418): it keeps Methods and Overview
open, reads the Evidence lines for its citation panel, and finds the References in the appendix.
The page has the same names in
``web/src/features/synthesis/reportHeadings.ts``, and a test checks the two agree."""


def synthesis_output_schema(protocol: Protocol) -> dict[str, Any]:
    """:data:`SYNTHESIS_OUTPUT_SCHEMA` for ``protocol``: ``research_questions`` is required when it
    has research questions and absent (so refused) when it has none (H6-19)."""
    schema = copy.deepcopy(SYNTHESIS_OUTPUT_SCHEMA)
    if protocol.research_questions:
        schema["required"] = [*schema["required"], "research_questions"]
    else:
        del schema["properties"]["research_questions"]
    return schema


def synthesis_output_rules(protocol: Protocol, included: Collection[str]) -> dict[str, Any]:
    """The protocol's rules for a synthesis, as a JSON schema the runtime checks after the output
    schema (``output_rules``), so a breach gets a correction turn instead of failing the stage:
    one entry per protocol question and per research question, by their ids, citations of
    included papers only and, when there are included papers, at least one citation of one, in a
    theme, a contradiction or the prose (H8-11). :func:`synthesis_from_output` stays the final
    check."""
    cited: dict[str, Any] = {"items": {"enum": sorted(included)}}
    question_items: dict[str, Any] = {
        "properties": {
            "question_id": {"enum": [q.id for q in protocol.questions]},
            "themes": {"items": {"properties": {"papers": cited}}},
            "contradictions": {"items": {"properties": {"papers": cited}}},
        }
    }
    questions = _one_each(
        [q.id for q in protocol.questions], "question_id", question_items, "synthesise"
    )
    properties: dict[str, Any] = {"questions": questions}
    if protocol.research_questions:
        ids = [r.id for r in protocol.research_questions]
        items = {"properties": {"research_question_id": {"enum": ids}}}
        properties["research_questions"] = _one_each(ids, "research_question_id", items, "answer")
    rules: dict[str, Any] = {"type": "object", "properties": properties}
    pattern = _citable(sorted(included))
    if pattern is not None:  # H8-11: a synthesis of included papers cites at least one
        rules["not"] = _uncited(pattern.pattern)
    return rules


def _uncited(pattern: str) -> dict[str, Any]:
    """A schema an output matches when it cites no paper: no theme, no contradiction and no
    included paper's id (``pattern``, :func:`_citable`'s) in any prose. Used under ``not``; its
    ``$comment`` is the correction the agent reads."""
    free = {"not": {"pattern": pattern}}
    return {
        "$comment": (
            "cites none of the included papers: give themes naming the papers they rest on "
            "(or name papers by id in the text)"
        ),
        "properties": {
            "overview": free,
            "questions": {
                "items": {
                    "properties": {
                        "summary": free,
                        "gaps": {"items": free},
                        "themes": {"maxItems": 0},
                        "contradictions": {"maxItems": 0},
                    }
                }
            },
            "research_questions": {"items": {"properties": {"answer": free}}},
        },
    }


def _one_each(ids: list[str], key: str, items: dict[str, Any], verb: str) -> dict[str, Any]:
    """An array rule: exactly one item per id in ``ids`` (by ``key``), each matching ``items``.

    Each id has its own ``contains``, so a rejection names one missing id per correction turn
    (the one the validator reports first)."""
    return {
        "minItems": len(ids),
        "maxItems": len(ids),
        "items": items,
        "allOf": [
            {
                "contains": {
                    "$comment": f"has no entry for {i}; {verb} each one exactly once",
                    "properties": {key: {"const": i}},
                    "required": [key],
                }
            }
            for i in ids
        ],
    }


def synthesis_from_output(output: Any, protocol: Protocol, included: set[str]) -> Synthesis:
    """The agent's output as a :class:`Synthesis`, questions in protocol order.

    Raises:
        SynthesisError: the output breaks the schema; a question or research question is missing,
            unknown or repeated; a cited paper is not one of ``included``; or ``included`` is not
            empty and the synthesis cites none of them, in themes, contradictions or prose
            (H8-11).
    """
    try:
        jsonschema.validate(output, synthesis_output_schema(protocol))
        synthesis = Synthesis.model_validate(output)
    except (jsonschema.ValidationError, ValidationError) as exc:
        raise SynthesisError(f"invalid synthesis output: {_short(exc)}") from exc
    wanted = [q.id for q in protocol.questions]
    given = [q.question_id for q in synthesis.questions]
    problems = []
    repeated = sorted({i for i in given if given.count(i) > 1})
    if repeated:
        problems.append(f"synthesised more than once: {', '.join(repeated)}")
    unknown = [i for i in given if i not in wanted]
    if unknown:
        problems.append(f"not in the protocol: {', '.join(unknown)}")
    missing = [i for i in wanted if i not in given]
    if missing:
        problems.append(f"not synthesised: {', '.join(missing)}")
    rq_wanted = [r.id for r in protocol.research_questions]
    rq_given = [r.research_question_id for r in synthesis.research_questions]
    rq_repeated = sorted({i for i in rq_given if rq_given.count(i) > 1})
    if rq_repeated:
        problems.append(f"research questions answered more than once: {', '.join(rq_repeated)}")
    rq_unknown = [i for i in rq_given if i not in rq_wanted]
    if rq_unknown:
        problems.append(f"research questions not in the protocol: {', '.join(rq_unknown)}")
    rq_missing = [i for i in rq_wanted if i not in rq_given]
    if rq_missing:
        problems.append(f"research questions not answered: {', '.join(rq_missing)}")
    strangers = [p for p in synthesis.cited() if p not in included]
    if strangers:
        problems.append(f"cites papers that are not included: {', '.join(strangers[:5])}")
    elif included and not cited_papers(synthesis, sorted(included)):
        problems.append(f"cites none of the {len(included)} included papers")
    if problems:
        raise SynthesisError("invalid synthesis: " + "; ".join(problems))
    order = {qid: n for n, qid in enumerate(wanted)}
    rq_order = {rid: n for n, rid in enumerate(rq_wanted)}
    return synthesis.model_copy(
        update={
            "questions": tuple(sorted(synthesis.questions, key=lambda q: order[q.question_id])),
            "research_questions": tuple(
                sorted(synthesis.research_questions, key=lambda r: rq_order[r.research_question_id])
            ),
        }
    )


def render_report(synthesis: Synthesis, store: Store, protocol: Protocol) -> str:
    """The report as Markdown (see the module doc); the same inputs give the same text."""
    return report_with_checks(synthesis, store, protocol)[0]


def report_with_checks(
    synthesis: Synthesis, store: Store, protocol: Protocol
) -> tuple[str, ReportChecks]:
    """The report (:func:`render_report`) and the quote and claim checks written into it."""
    papers = {pid: store.read_paper(pid) for pid in store.list_papers()}
    keys = citation_keys([papers[pid] for pid in store.list_papers()])
    questions = {q.id: q for q in protocol.questions}
    answers = final_answers(store)
    counts = reported_identification(store)  # as prisma.json counts them (H9-2)
    screened = len(final_decisions(store))
    included_ids = included_papers(store)
    included = len(included_ids)

    def cite(ids: tuple[str, ...]) -> str:
        return "[" + "; ".join(keys[p] for p in ids) + "]"

    citable = _citable(included_ids)

    def prose(text: str) -> str:
        """``text`` as plain text with each included paper's id turned into its ``[key]``."""
        return _cite_prose(_plain(text), keys, citable)[0]

    from literate.core.synthesis_plan import report_sections

    methods, summary = report_sections(store, protocol)  # both empty unless quality_scoring
    lines = [
        f"# {_plain(store.meta.name)}: literature review report",
        "",
        f"**Review question.** {_plain(protocol.review_question)}",
        "",
        f"## {METHODS_HEADING}",
        "",
        (
            f"Records identified: {counts.records_from_databases} from databases, "
            f"{counts.records_from_uploads} uploaded, {counts.records_from_citation_searching} "
            f"from citation searching; {counts.duplicates_removed} duplicates removed, "
            f"{counts.records_after_duplicates_removed} records after duplicates removed. "
            f"Papers screened: {screened}. Papers included: {included}."
            + (f" {recorded_sentence(counts)}" if counts.recorded else "")
        ),
        *methods,
        "",
        f"## {OVERVIEW_HEADING}",
        "",
        prose(synthesis.overview),
    ]
    findings = {item.question_id: item for item in synthesis.questions}

    def findings_of(item: QuestionSynthesis, level: str, note: str = "") -> list[str]:
        question = questions[item.question_id]
        gap = " (across the papers)" if question.kind == "gap" else ""
        out = ["", f"{level} {item.question_id}. {_plain(question.text)}{gap}", ""]
        out += [f"*{note}*", ""] if note else []
        out.append(prose(item.summary))
        for title, rows in (
            (
                "Themes",
                [
                    f"- **{_plain(t.name)}**: {prose(t.description)} {cite(t.papers)}"
                    for t in item.themes
                ],
            ),
            ("Gaps", [f"- {prose(g)}" for g in item.gaps]),
            (
                "Contradictions",
                [f"- {prose(c.description)} {cite(c.papers)}" for c in item.contradictions],
            ),
        ):
            if rows:
                out += ["", f"{level}# {title}", "", *rows]
        return out

    if not protocol.research_questions:
        for item in synthesis.questions:
            lines += findings_of(item, "##")
    else:
        answered = {r.research_question_id: r.answer for r in synthesis.research_questions}
        for rq in protocol.research_questions:
            lines += ["", f"## {rq.id}. {_plain(rq.text)}", ""]
            lines.append(prose(answered[rq.id]))
            for q in protocol.questions:
                if q.serves and q.serves[0] == rq.id:
                    also = f"Also serves {', '.join(q.serves[1:])}." if len(q.serves) > 1 else ""
                    lines += findings_of(findings[q.id], "###", also)
        unmapped = [q for q in protocol.questions if not q.serves]
        if unmapped:
            lines += ["", "## Other questions"]
            for q in unmapped:
                lines += findings_of(findings[q.id], "###")
    cited = sorted(cited_papers(synthesis, included_ids), key=lambda p: keys[p])
    from literate.core.report_checks import check_report, checks_section

    checks = check_report(synthesis, store, protocol, answers, cited, included_ids)
    lines += [
        *summary,
        *checks_section(checks, keys, prose, _plain),
        "",
        f"## {EVIDENCE_HEADING}",
        "",
    ]
    for pid in cited:
        lines += [f"### [{keys[pid]}] {_plain(papers[pid].title)}", ""]
        for question in protocol.extract_questions:
            qid = question.id
            final = answers.get(pid, {}).get(qid)
            if final is None:
                lines.append(f"- {qid}: no answer")
                continue
            answer = final.answer
            if answer.found:
                lines.append(
                    f"- {qid}: {_plain(answer.answer)} (p. {answer.page}: "
                    f'"{_plain(answer.quote or "")}"; quote check: '
                    f"{checks.status_of(pid, qid) or 'not_found'}; "
                    f"{final.source})"
                )
            else:
                lines.append(f"- {qid}: not reported ({final.source})")
        lines.append("")
    lines += [f"## {REFERENCES_HEADING}", ""]
    lines += [f"- [{keys[pid]}] {_reference(papers[pid])}" for pid in cited]
    return "\n".join(lines).rstrip() + "\n", checks


def _citable(ids: list[str]) -> re.Pattern[str] | None:
    """A pattern matching any of ``ids`` as a whole token (no word character or hyphen beside it),
    longest first; ``None`` when there are none."""
    if not ids:
        return None
    alternatives = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alternatives})(?![\w-])")


def _cite_prose(
    text: str, keys: dict[str, str], ids: re.Pattern[str] | None
) -> tuple[str, list[str]]:
    """``text`` with included paper ids as citations: a list made only of ids, in parentheses or
    brackets (``(p-a, p-b)``, ``[p-a]``), becomes ``[Ka; Kb]``, and any other id ``[Ka]``; and the
    ids found, in order. Keys are alphanumeric, so a key put in never matches an id again."""
    if ids is None:
        return text, []
    found: list[str] = []
    one = ids.pattern
    group = re.compile(rf"[(\[]\s*({one}(?:\s*[,;]\s*{one})*)\s*[)\]]")

    def as_group(match: re.Match[str]) -> str:
        members = ids.findall(match.group(1))
        found.extend(members)
        after = text[match.end() : match.end() + 1]
        space = " " if after in ("(", "[") else ""  # "[K](…" would render as a link
        return "[" + "; ".join(keys[m] for m in members) + "]" + space

    def as_one(match: re.Match[str]) -> str:
        found.append(match.group(0))
        after = text_now[match.end() : match.end() + 1]
        space = " " if after in ("(", "[") else ""  # "[K](…" would render as a link
        return f"[{keys[match.group(0)]}]{space}"

    text_now = group.sub(as_group, text)
    return ids.sub(as_one, text_now), found


def prose_citations(synthesis: Synthesis, included: list[str]) -> list[str]:
    """The included papers the synthesis names by id in its prose (overview, summaries, gaps,
    theme and contradiction text, research question answers), in order, once each.

    It reads the raw text while :func:`render_report` cites after :func:`_plain`; the two agree
    because ``_plain`` changes only whitespace, ``&<>`` (to entities ending in ``;``) and a
    leading marker, never a word character or hyphen beside an id. Keep it so."""
    ids = _citable(included)
    if ids is None:
        return []
    texts = [synthesis.overview]
    for item in synthesis.questions:
        texts += [item.summary, *item.gaps]
        texts += [t.description for t in item.themes]
        texts += [c.description for c in item.contradictions]
    texts += [r.answer for r in synthesis.research_questions]
    return list(dict.fromkeys(m for text in texts for m in ids.findall(text)))


def cited_papers(synthesis: Synthesis, included: list[str]) -> list[str]:
    """Every paper the report cites: theme and contradiction citations, then papers named in
    the prose (:func:`prose_citations`), once each. Evidence and References list these."""
    return list(dict.fromkeys([*synthesis.cited(), *prose_citations(synthesis, included)]))


def report_cited(store: Store, report: str) -> list[str]:
    """The included papers a rendered report lists under References, in library order: the
    report's citations, as :func:`render_report` writes them (keep the two in step)."""
    _, found, references = report.rpartition(f"\n## {REFERENCES_HEADING}\n")
    if not found:
        return []
    included = included_papers(store)
    keys = citation_keys([store.read_paper(pid) for pid in store.list_papers()])
    listed = set(re.findall(r"^- \[([^\]]+)\]", references, re.MULTILINE))
    return [pid for pid in included if keys[pid] in listed]


@approval_check("synthesis")
def report_cites_included_papers(store: Store, by: str) -> str | None:
    """Refuse to approve ``synthesis`` while papers are included and the latest report cites none
    of them (H8-11): a synthesis with no citations is not a synthesis of the evidence. With no
    included papers, the "nothing to synthesise" report may be approved."""
    included = included_papers(store)
    if not included:
        return None
    latest = store.read_latest("report")
    if latest is None:
        return f"there is no report to approve; {_papers(len(included))} included"
    cited = report_cited(store, latest[1])
    if cited:
        return None
    return (
        f"report v{latest[0]} cites none of the {_papers(len(included))} included; "
        "run synthesis again"
    )


def _papers(n: int) -> str:
    return f"{n} paper{'' if n == 1 else 's'}"


def _sentence(text: str) -> str:
    """``text`` as plain text ending in one mark: a full stop only when it has none (#939)."""
    line = _plain(text)
    return line if line.endswith((".", "?", "!")) else f"{line}."


def _reference(paper: PaperRecord) -> str:
    authors = "; ".join(_plain(a) for a in paper.authors) or "Anonymous"
    parts = [f"{authors} ({paper.year or 'n.d.'}). {_sentence(paper.title)}"]
    if paper.venue:
        parts.append(_sentence(paper.venue))
    if paper.doi:
        parts.append(f"doi:{_plain(paper.doi)}")
    return " ".join(parts)


_BLOCK_START = re.compile(r"^[#\-*+=|`~]")  # ">" is already an entity
_NUMBERED = re.compile(r"^(\d+)([.)])(\s|$)")


def _plain(text: str) -> str:
    """``text`` on one line as plain text: no heading, block, list or HTML can start from it.

    ``&``, ``<`` and ``>`` become entities (so no raw HTML renders), a leading block marker is
    escaped with a backslash, and a leading ``1.`` becomes ``1\\.`` as CommonMark expects.
    """
    line = " ".join(text.split())
    line = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if _NUMBERED.match(line):
        return _NUMBERED.sub(r"\1\\\2\3", line, count=1)
    return "\\" + line if _BLOCK_START.match(line) else line


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"
