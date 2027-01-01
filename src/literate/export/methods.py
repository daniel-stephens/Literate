"""The methods section, generated from the log (H8-8), and the data bundle (PRISMA 2020 item 27).

:func:`methods_md` writes ``reports/methods.md``: what the review did, in the order of a methods
section, with every number a link to the file it was computed from. A number is written as
``[value](source "key")``; the key names the fact, so a test parses each one back out and
compares it with the log. A stage the project did not run is stated as not run, never left out.

Standards it reports against:

* PRISMA 2020 (Page MJ et al., BMJ 2021;372:n71): item 8 (selection process, including automation
  tools), item 9 (data collection process, including automation tools), item 23c (limitations of
  the review processes) and item 27 (availability of data, code and other materials).
* Flemyng E, Noel-Storr A, Macura B, Gartlehner G, Thomas J, et al. *Position statement on
  artificial intelligence (AI) use in evidence synthesis across Cochrane, the Campbell
  Collaboration, JBI, and the Collaboration for Environmental Evidence 2025.* JBI Evid Synth.
  2025;23(11):2162-2166 (PMC12594113): authors are accountable for their synthesis, AI is used
  with human oversight, and AI that makes or suggests judgements is fully and transparently
  reported.

:func:`availability_zip` writes ``reports/availability.zip``: the records themselves, laid out as
in the project folder so ``methods.md``'s links resolve inside it, and a ``manifest.json`` with
each file's SHA-256 and Literate's version and git commit. Uploaded files (PDFs and search
exports) may be copyrighted: they are listed by name and hash only. Hidden files such as ``.env``
are never read.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from literate import __version__
from literate.core.amend import amendments
from literate.core.answers import REVIEW_AGENT, final_answers
from literate.core.appraisal import (
    APPRAISAL_AGENT,
    APPRAISAL_DESIGN_CORRECTED,
    included_studies,
    standing,
)
from literate.core.calibration import calibration_report, cohen_kappa
from literate.core.decisions import (
    FILTER,
    FILTER_AGENT,
    FULLTEXT,
    FULLTEXT_AGENT,
    SCREENING_AGENTS,
    final_decisions,
    fulltext_candidates,
    is_person,
    latest_agent_decisions,
)
from literate.core.dual import agent_before_reveal, hidden_verdicts, is_dual, phase_report
from literate.core.guide import GUIDE_ADOPTED, adopted_guide, guide_was_adopted
from literate.core.holdout import KAPPA_THRESHOLD, checks
from literate.core.learning import learning_rounds
from literate.core.miss_rate import agent_alone_excludes, miss_rate, superseded_checks
from literate.core.model_changes import model_changes
from literate.core.model_check import MODEL_CHECK_AGENT
from literate.core.models import CostRecord, Decision
from literate.core.overturns import GUIDE_AGENT
from literate.core.prisma import prisma_2020, uses_prisma_2020
from literate.core.recorded import recorded_searches
from literate.core.store import DocumentKind, UnknownRecordError
from literate.core.store_api import Store
from literate.core.studies import studies
from literate.core.synthesis_plan import approved_plan, plan_version_of
from literate.core.versions import screening_versions

METHODS_MD = "methods.md"
AVAILABILITY_ZIP = "availability.zip"
MANIFEST = "manifest.json"
REVEALED = "screening.revealed"
"""A verdict shown to the person (contract C6): agreement uses the agent's decision before it."""
PHASES = {FILTER: "Title and abstract screening", FULLTEXT: "Full-text screening"}
POSITION_STATEMENT = (
    "Flemyng E, Noel-Storr A, Macura B, Gartlehner G, Thomas J, et al. Position statement on "
    "artificial intelligence (AI) use in evidence synthesis across Cochrane, the Campbell "
    "Collaboration, JBI, and the Collaboration for Environmental Evidence 2025. JBI Evid Synth. "
    "2025;23(11):2162-2166. PMC12594113."
)
PRISMA_2020 = (
    "Page MJ, McKenzie JE, Bossuyt PM, et al. The PRISMA 2020 statement: an updated guideline "
    "for reporting systematic reviews. BMJ. 2021;372:n71."
)
BUNDLED = (
    "project.yaml",
    "config.yaml",
    "decisions.jsonl",
    "retrievals.jsonl",
    "studies.jsonl",
    "answers.jsonl",
    "appraisals.jsonl",
    "events.jsonl",
    "costs.jsonl",
)
"""Top-level files in the bundle (``chat.jsonl`` is conversation, not a record of the method)."""
BUNDLED_DIRS = ("protocol", "searches", "reports")
WITHHELD_DIRS = ("files",)
"""Uploaded PDFs and search exports: listed by name and hash, never copied (copyright)."""


class _Doc:
    """Markdown lines, and every linked number with its key (the test reads them back)."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.numbers: dict[str, str] = {}

    def n(self, value: object, source: str, key: str) -> str:
        text = _fmt(value)
        if key in self.numbers:
            raise ValueError(f"number key {key!r} used twice")
        self.numbers[key] = text
        return f'[{text}]({source} "{key}")'

    def add(self, *lines: str) -> None:
        self.lines.extend(lines)


def _fmt(value: object) -> str:
    if value is None:
        return "undefined"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _pct(part: int, whole: int) -> str | None:
    return None if whole == 0 else f"{100 * part / whole:.1f}%"


def _share(value: float | None) -> str | None:
    return None if value is None else f"{100 * value:.1f}%"


def _code(text: str) -> str:
    return "`" + text.replace("`", "'") + "`"


def _quote(text: str) -> str:
    return "“" + " ".join(text.split()) + "”"


_CHECKOUT = Path(__file__).resolve().parents[3]
"""The repository root when Literate runs from its own checkout (``src/literate/export``)."""


def git_commit() -> str:
    """The git commit Literate runs from, or ``unknown`` outside its own checkout (an install
    inside another repository must not report that repository's commit)."""
    if not (_CHECKOUT / ".git").exists() or not (_CHECKOUT / "src" / "literate").is_dir():
        return "unknown"
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_CHECKOUT,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() or "unknown"


# ---- sections ------------------------------------------------------------------------------------


def _protocol(doc: _Doc, store: Store) -> None:
    meta = store.meta
    doc.add("## Protocol and registration", "")
    if meta.protocol_version == 0:
        doc.add("No protocol was adopted: not run.", "")
        return
    src = f"../protocol/questions.v{meta.protocol_version:03d}.yaml"
    text = (
        f"The protocol in force is version {doc.n(meta.protocol_version, src, 'protocol.version')}."
    )
    reg = meta.registration
    if reg is None and not meta.not_registered:
        text += " No registration of the protocol is recorded."
    elif reg is None:
        text += " The protocol was not registered."
    else:
        when = doc.n(reg.registered_on.isoformat(), "../project.yaml", "registration.date")
        text += f" It was registered with {reg.registry} as {_code(reg.id)} on {when}."
    doc.add(text, "")
    found = amendments(store)
    count = doc.n(len(found), "../events.jsonl", "amendments")
    if not found:
        doc.add(f"Amendments: {count}.", "")
        return
    doc.add(f"Amendments: {count}.", "")
    for i, a in enumerate(found, 1):
        old = doc.n(a.from_version, "../events.jsonl", f"amendment.{i}.from")
        new = doc.n(a.version, "../events.jsonl", f"amendment.{i}.to")
        back = f"; the review went back to {_code(a.went_back_to)}" if a.went_back_to else ""
        doc.add(f"- Version {old} to {new}, by {a.by}: {_quote(a.reason)}{back}.")
    doc.add("")


def _search(doc: _Doc, store: Store) -> None:
    doc.add("## Search", "")
    runs = []
    for run_id in store.list_search_runs():
        try:
            runs.append(store.read_search_run(run_id))
        except UnknownRecordError:
            continue
    imports = [r for r in runs if r.kind == "import"]
    searches = [r for r in runs if r.kind == "full"]
    uploads = len(
        {e.data.get("paper_id") for e in store.read("events") if e.kind == "ingest.done"} - {None}
    )
    recorded, unreadable = recorded_searches(store)
    # an import line reports a search that was also imported, with the recorded count when it
    # differs from the records in the file (#1051)
    hit_count = {
        (r.database.strip().lower(), " ".join(r.query.split())): r.retrieved
        for r in recorded
        if r.imported and r.retrieved != r.import_records
    }
    recorded = tuple(r for r in recorded if not r.imported)
    if not imports and not searches and not recorded:
        doc.add(
            "No database search was recorded"
            + (f" (the latest query plan could not be read: {unreadable})." if unreadable else "."),
            "",
        )
    if recorded:
        doc.add(
            "The person ran these queries on each database's own site and recorded the records "
            "each retrieved:",
            "",
        )
    for i, ran in enumerate(recorded, 1):
        src = f"../searches/help.v{ran.version:03d}.yaml"
        when = "an unrecorded date" if ran.searched_on is None else ran.searched_on.isoformat()
        hits = doc.n(ran.retrieved, src, f"recorded.{i}.records")
        query = " ".join(ran.query.split())
        doc.add(f"- {ran.database}, searched on {when}: {hits} records. Query: {_code(query)}.")
    for r in imports:
        src = f"../searches/{r.run_id}.json"
        when = (
            "an unrecorded date"
            if r.searched_on is None
            else doc.n(r.searched_on.isoformat(), src, f"search.{r.run_id}.date")
        )
        held = (
            "an unrecorded number of"
            if r.records_in_file is None
            else doc.n(r.records_in_file, src, f"search.{r.run_id}.records")
        )
        parts = [f"- {r.database}" + (f" via {r.platform}" if r.platform else "")]
        parts.append(f", searched on {when}: {held} records")
        reported = hit_count.get((r.database.strip().lower(), " ".join(r.query.split())))
        if reported is not None:
            parts.append(f" in the export; the database reported {reported} records retrieved")
        parts.append(f". Query: {_code(r.query)}.")
        if r.limits:
            parts.append(f" Limits: {_code(r.limits)}.")
        if r.filters:
            parts.append(f" Filters: {_code(r.filters)}.")
        doc.add("".join(parts))
    for r in searches:
        src = f"../searches/{r.run_id}.json"
        hits = doc.n(len(r.records), src, f"search.{r.run_id}.records")
        when = doc.n(r.time.date().isoformat(), src, f"search.{r.run_id}.date")
        limit = (
            "no recorded limit on records"
            if r.limit is None
            else f"at most {doc.n(r.limit, src, f'search.{r.run_id}.limit')} records asked for"
        )
        doc.add(
            f"- {r.database} ({r.status}), run by Literate on {when}: {hits} records "
            f"({limit}). Query: {_code(r.query)}."
        )
    duplicates = 0
    seen: set[str] = set()
    for e in store.read("events"):
        # the first merge of each import or plan counts; a retry finds only its own records again
        run, plan = e.data.get("import_run_id"), e.data.get("plan_version")
        key = f"import:{run}" if run is not None else f"plan:{plan}"
        if e.kind == "papers.merged" and (run, plan) != (None, None) and key not in seen:
            seen.add(key)
            duplicates += int(e.data.get("duplicates", 0))
    if uses_prisma_2020(store):
        # as prisma.json reports them: an import record that matched an earlier upload is not a
        # duplicate removed, and that upload is not one that matched no search (#430, H9-2)
        flow = prisma_2020(store)
        duplicates, uploads = flow.duplicates_removed, flow.records_uploaded
    # both numbers are read from the event log and, in a PRISMA 2020 review, the paper records too:
    # the note names them, since a count of events alone gives other numbers (review of #465)
    note = (
        " Counted as in the flow diagram (`prisma.json`), from the event log and the paper records:"
        " an upload that a later import's record matched counts in that import's column, and that"
        " record is not a duplicate removed."
        if uses_prisma_2020(store)
        else ""
    )
    doc.add(
        "",
        "Duplicates removed when merging searches: "
        f"{doc.n(duplicates, '../events.jsonl', 'duplicates')}. "
        f"Papers uploaded directly: {doc.n(uploads, '../events.jsonl', 'uploads')}.{note}",
        "",
    )


def _before_reveal(store: Store, stage: str) -> dict[str, Decision]:
    """The agent's decision per paper as it stood when the person first saw a verdict."""
    current = latest_agent_decisions(store, stage)
    revealed: dict[str, datetime] = {}
    for e in store.read("events"):
        paper = e.data.get("paper_id")
        if e.kind == REVEALED and e.stage == stage and isinstance(paper, str):
            revealed.setdefault(paper, e.time)
    agent = SCREENING_AGENTS[stage]
    earlier: dict[str, Decision] = {}
    for d in store.read("decisions"):
        late = d.paper_id not in revealed or d.time > revealed[d.paper_id]
        if d.stage == stage and d.by == agent and not late:
            earlier[d.paper_id] = d
    return {p: earlier.get(p, d) for p, d in current.items()}


def _screening(doc: _Doc, store: Store, stage: str) -> dict[str, int]:
    """One phase's paragraph; returns the counts the AI statement needs."""
    k = f"{stage}."
    doc.add(f"## {PHASES[stage]}", "")
    if stage not in store.settings.checkpoints:
        doc.add(f"Not part of a {store.meta.review_type} review's method: not run.", "")
        return {}
    versions = screening_versions(store)
    allowed = set(fulltext_candidates(store) if stage == FULLTEXT else store.list_papers())
    mine = [
        d
        for d in store.read("decisions")
        if d.stage == stage and d.protocol_version in versions and d.paper_id in allowed
    ]
    # two reviewers: the agent's decisions as the person first met them, whatever send-back or
    # re-screen came since (#415), so "the agent decided" and the overturns do not move either
    before = agent_before_reveal(store, stage) if is_dual(store) else _before_reveal(store, stage)
    agent = {p: d for p, d in before.items() if p in allowed}
    screens: dict[str, Decision] = {}
    adjudications: dict[str, Decision] = {}
    screeners: dict[str, set[str]] = defaultdict(set)
    for d in mine:
        if not is_person(d.by):
            continue
        if d.role == "adjudicate":
            adjudications[d.paper_id] = d
        else:
            screens[d.paper_id] = d
            screeners[d.paper_id].add(d.by)
    final = {p: f for p, f in final_decisions(store, stage).items() if p in allowed}
    if not final:
        doc.add("No paper was screened in this phase: not run.", "")
        return {}

    def num(value: object, key: str) -> str:
        return doc.n(value, "../decisions.jsonl", k + key)

    blind = sum(1 for d in screens.values() if d.blind)
    people = sorted({d.by for d in screens.values()})
    two = sum(1 for names in screeners.values() if len(names) > 1)
    unchecked = sum(1 for f in final.values() if f.source == "agent")
    doc.add(
        f"Papers screened: {num(len(final), 'screened')}. The agent decided "
        f"{num(len(agent), 'agent')}; a person decided {num(len(screens), 'person')}"
        f" ({num(blind, 'blind')} of them blind, without seeing the agent's verdict), "
        f"by {', '.join(people) or 'nobody'}. Papers screened by two different people: "
        f"{num(two, 'two_people')}. Papers whose decision is the agent's, unchecked by "
        f"a person: {num(unchecked, 'unchecked')}.",
        "",
    )
    # In a two-reviewer review the figures are the Disagreements panel's own (phase_report): the
    # person's blind decision against the agent's before the reveal, so a re-screen after the
    # reveal changes nothing published and GET /dual and this file never differ (#415).
    dual = phase_report(store, stage) if is_dual(store) else None
    pairs = [(agent[p].decision, d.decision) for p, d in screens.items() if p in agent]
    agree = sum(a == h for a, h in pairs)
    prevalence = sum(h == "include" for _, h in pairs)
    # against decisions a person made: an agent's own unchecked include would count itself
    included = [
        p
        for p, f in final.items()
        if f.decision.decision == "include" and f.source == "person" and p in agent
    ]
    kept = sum(1 for p in included if agent[p].decision != "exclude")
    n_pairs = dual.pairs if dual else len(pairs)
    agreement = _share(dual.agreement) if dual else _pct(agree, len(pairs))
    kappa = dual.kappa if dual else cohen_kappa(pairs)
    includes = _share(dual.prevalence) if dual else _pct(prevalence, len(pairs))
    recall = _share(dual.recall) if dual else _pct(kept, len(included))
    final_includes = dual.final_includes if dual else len(included)
    whose = "the person's blind decision" if dual else "the person"
    doc.add(
        f"Agreement between the agent (before any verdict was shown) and {whose} on "
        f"{num(n_pairs, 'pairs')} papers: {num(agreement, 'agreement')}"
        f", Cohen's kappa {num(kappa, 'kappa')} at a prevalence of includes "
        f"(by the person) of {num(includes, 'prevalence')}.",
        "",
    )
    overturned = sum(
        1
        for p, d in screens.items()
        if p in agent and not d.blind and d.time > agent[p].time and d.decision != agent[p].decision
    )
    by = sorted({d.by for d in adjudications.values()})
    doc.add(
        "The agent's recall on the final includes a person made or checked (the share the "
        f"agent did not exclude): "
        f"{num(recall, 'recall')} of "
        f"{num(final_includes, 'final_includes')}. Overturns of the agent's decision by a "
        f"person who saw it: {num(overturned, 'overturns')}. Adjudications: "
        f"{num(len(adjudications), 'adjudications')}" + (f", by {', '.join(by)}." if by else "."),
        "",
    )
    if stage == FILTER:
        _miss_rate(doc, store)
    if stage == FULLTEXT:
        reasons = Counter(
            f.decision.criterion for f in final.values() if f.decision.decision == "exclude"
        )
        listed = ", ".join(
            f"{_code(c)} {num(n, f'excluded.{c}')}" for c, n in sorted(reasons.items())
        )
        doc.add(
            "Each full-text exclusion names one reason: the first exclusion criterion that "
            f"applies, in protocol order, or {_code('other')} with the person's own words. "
            f"Exclusions by reason: {listed or 'none'}.",
            "",
        )
    if stage == FILTER:
        _calibration(doc, store)
    return {"agent": len(agent), "unchecked": unchecked, "overturns": overturned}


def _miss_rate(doc: _Doc, store: Store) -> None:
    """The measured miss rate of title-and-abstract screening (H13-9): the checked sample of the
    agent's excludes and what it says about recall, or that no check was made."""
    if is_dual(store):
        # no check can be started there (start_check refuses), and none is needed
        doc.add(
            "Miss-rate check: not applicable. In a two-reviewer review a person screens every "
            "record blind to the agent's verdict, so the agent excludes no record on its own "
            "and there is no unchecked exclusion to sample.",
            "",
        )
        return
    check = miss_rate(store)
    excluded = [
        d for d in latest_agent_decisions(store, FILTER).values() if d.decision == "exclude"
    ]
    unchecked = agent_alone_excludes(store) or hidden_verdicts(store, FILTER)
    if check is None and excluded and not unchecked:
        doc.add(
            "Miss-rate check: no sample of the current screening was needed: a person has "
            "decided every record the agent excluded in the current screening.",
            "",
        )
        return
    if check is None or not check.checked:
        started = "" if check is None else " A check was started but none of its sample is decided."
        earlier = superseded_checks(store)
        before = (
            ""
            if not earlier
            else f" ({earlier} earlier sample{'' if earlier == 1 else 's'} checked a screening "
            "the agent has since redone, and no longer applies.)"
        )
        doc.add(
            "Miss-rate check: no sample of the records the agent excluded in the current "
            "screening was checked by a person, so the share of relevant records it excluded "
            f"is not measured.{started}{before}",
            "",
        )
        return

    def num(value: object, key: str) -> str:
        return doc.n(value, "../events.jsonl", f"miss_rate.{key}")

    def pct(value: float | None, key: str) -> str:
        return num(None if value is None else f"{value * 100:.1f}%", key)

    left = len(check.remaining)
    draws = "" if check.draws == 1 else f", in {check.draws} draws that are pooled here"
    unsure = (
        ""
        if not check.found_unsure
        else f" ({check.found_unsure} of them marked unsure, counted as found)"
    )
    doc.add(
        f"Miss-rate check: {num(len(check.sample), 'sample')} of the "
        f"{num(check.population, 'population')} records the agent had excluded without a "
        f"person's decision were drawn at random (seeded{draws}) and screened by "
        f"{', '.join(check.checkers)}, who saw the agent's verdict. Of the "
        f"{num(len(check.checked), 'checked')} checked, {num(len(check.misses), 'misses')} "
        f"should not have been excluded{unsure}"
        + (f" ({left} of the sample not yet checked)." if left else "."),
        f"Estimated share of the agent's excludes that are relevant: {pct(check.rate, 'rate')} "
        f"(95% Wilson interval {pct(check.rate_low, 'rate_low')} to "
        f"{pct(check.rate_high, 'rate_high')}). Estimated recall of this screening, with "
        f"{num(check.included, 'included')} records included and "
        f"{num(check.unchecked_excludes, 'unchecked')} agent excludes left unchecked: "
        f"{pct(check.recall, 'recall')} ({pct(check.recall_low, 'recall_low')} to "
        f"{pct(check.recall_high, 'recall_high')}).",
        "",
    )


def _calibration(doc: _Doc, store: Store) -> None:
    cal = calibration_report(store)
    ev = "../decisions.jsonl"
    if not cal.labelled:
        doc.add("Calibration: not run.", "")
    else:
        doc.add(
            "Calibration: a person labelled "
            f"{doc.n(len(cal.labelled), ev, 'calibration.labelled')} papers; on the "
            f"{doc.n(cal.n, ev, 'calibration.n')} the agent also screened, agreement "
            f"{doc.n(_share(cal.agreement), ev, 'calibration.agreement')}, "
            f"Cohen's kappa {doc.n(cal.kappa, ev, 'calibration.kappa')}. Learning rounds: "
            f"{doc.n(len(learning_rounds(store)), ev, 'learning.rounds')}.",
            "",
        )
    done = checks(store)
    if not done:
        doc.add("Blind check: not run.", "")
    for i, c in enumerate(done, 1):  # i keys the numbers; the text does not show it
        bar = doc.n(KAPPA_THRESHOLD, "../events.jsonl", f"check.{i}.threshold")
        if c.passed:
            end = f"at or above {bar}, so the agent screened the rest"
        elif c.accepted is not None:
            end = f"below {bar}; a person chose to go ahead: {_quote(c.accepted)}"
        else:
            end = f"below {bar}; the person did not go ahead with the agent"
        doc.add(
            f"- Blind check: {doc.n(c.n, '../events.jsonl', f'check.{i}.n')} papers labelled "
            f"before the agent saw them, Cohen's kappa "
            f"{doc.n(c.kappa, '../events.jsonl', f'check.{i}.kappa')}, {end}."
        )
    if done:
        doc.add("")
    guide = adopted_guide(store)
    if guide is None:
        if guide_was_adopted(store):  # as item 8 of the PRISMA 2020 checklist says (#761)
            # true whether the criteria were amended since or the adopted file cannot be read
            doc.add(
                "A screening guide was adopted earlier, but none is in force under the current "
                "criteria.",
                "",
            )
        else:
            doc.add(
                "No screening guide was adopted: the agent screened from the protocol alone.", ""
            )
        return
    adopter = next(
        (
            e.by
            for e in reversed(store.read("events"))
            if e.kind == GUIDE_ADOPTED and e.data.get("version") == guide.version
        ),
        None,
    )
    src = f"../protocol/screening-guide.v{guide.version:03d}.yaml"
    learned = (
        "drafted by the guide agent from the reviewer's labels and notes (H3-4, H3-5)"
        if guide.guide.by == GUIDE_AGENT
        else f"written by {guide.guide.by} from their own labels"
    )
    doc.add(
        f"The agent read screening guide version {doc.n(guide.version, src, 'guide.version')} "
        f"({doc.n(len(guide.guide.rules), src, 'guide.rules')} rules), {learned}, adopted by "
        f"{adopter or 'a person'}. The agent's screening was therefore learned from the reviewer's "
        "labels, and its agreement with that reviewer is not independent of them.",
        "",
    )


def _retrieval(doc: _Doc, store: Store) -> None:
    doc.add("## Reports not retrieved", "")
    latest = {r.paper_id: r for r in store.read("retrievals")}
    missing = [r for r in latest.values() if r.status == "not_retrieved"]
    src = "../retrievals.jsonl"
    doc.add(f"Reports sought but not retrieved: {doc.n(len(missing), src, 'not_retrieved')}.")
    for i, (reason, count) in enumerate(sorted(Counter(r.reason for r in missing).items()), 1):
        doc.add(f"- {_quote(reason)}: {doc.n(count, src, f'not_retrieved.{i}')}")
    found = studies(store)
    multi = sum(1 for s in found.values() if len(s.report_ids) > 1)
    doc.add(
        "",
        f"Reports linked as one study: {doc.n(multi, '../studies.jsonl', 'studies.linked')} "
        "studies have more than one report.",
        "",
    )


def _extraction(doc: _Doc, store: Store) -> int:
    doc.add("## Data extraction", "")
    rows = [a for row in final_answers(store).values() for a in row.values()]
    if not rows:
        doc.add("No answers were extracted: not run.", "")
        return 0
    src = "../answers.jsonl"
    found = [r.answer for r in rows if r.answer.found]
    checks_: Counter[str] = Counter(a.quote_check or "unchecked" for a in found)
    by_person = sum(1 for r in rows if r.source == "person")
    verified = sum(1 for r in rows if r.source == "agent" and r.answer.verified_by)
    parts = ", ".join(
        f"{name} {doc.n(checks_.get(name, 0), src, 'quotes.' + name)}"
        for name in ("exact", "fuzzy", "wrong_page", "not_found", "unchecked")
    )
    doc.add(
        f"Answers: {doc.n(len(rows), src, 'answers')}, of which "
        f"{doc.n(len(found), src, 'answers.found')} quote the paper; the automatic quote check "
        f"found them: {parts}. Answers given or corrected by a person: "
        f"{doc.n(by_person, src, 'answers.person')}. The agent's answers left unverified: "
        f"{doc.n(len(rows) - by_person - verified, src, 'answers.unverified')}.",
        "",
    )
    return len(rows) - by_person


def _appraisal(doc: _Doc, store: Store) -> int:
    doc.add("## Quality appraisal", "")
    records = standing(store)  # not judgements a relink left behind (#772)
    if store.settings.appraisal_tool is None and not records:
        doc.add(f"Not part of a {store.meta.review_type} review's method: not run.", "")
        return 0
    if not records:
        doc.add("No study was appraised: not run.", "")
        return 0
    src = "../appraisals.jsonl"
    tools = sorted({f"{r.tool} {r.tool_version}" for r in records})
    agent: dict[tuple[str, str], str] = {}
    person: dict[tuple[str, str], str] = {}
    for r in records:
        (person if is_person(r.by) else agent)[(r.study_id, r.item_id)] = r.judgement
    both = [k for k in agent if k in person]
    same = sum(agent[k] == person[k] for k in both)
    doc.add(
        f"Tool: {', '.join(_code(t) for t in tools)}. Studies appraised: "
        f"{doc.n(len({r.study_id for r in records}), src, 'appraisal.studies')}. The agent judged "
        f"{doc.n(len(agent), src, 'appraisal.agent')} items and a person "
        f"{doc.n(len(person), src, 'appraisal.person')}; on the "
        f"{doc.n(len(both), src, 'appraisal.both')} judged by both they agreed on "
        f"{doc.n(_pct(same, len(both)), src, 'appraisal.agreement')}, and the person overrode "
        f"{doc.n(len(both) - same, src, 'appraisal.overrides')}.",
        "",
    )
    corrected = {
        (e.data.get("study_id"), e.data.get("design"))
        for e in store.read("events")
        if e.kind == APPRAISAL_DESIGN_CORRECTED and e.by is not None and is_person(e.by)
    }  # counted while the study still carries the corrected design (a re-run may replace it)
    designs = [s for s in included_studies(store) if (s.study_id, s.design) in corrected]
    if designs:
        doc.add(
            "Study designs corrected by a person, with a reason: "
            f"{doc.n(len(designs), '../events.jsonl', 'appraisal.designs_by_person')} "
            f"({', '.join(_code(f'{s.study_id}: {s.design}') for s in designs[:10])}"
            f"{', …' if len(designs) > 10 else ''}).",
            "",
        )
    return sum(1 for k in agent if k not in person)


def _synthesis(doc: _Doc, store: Store) -> None:
    doc.add("## Synthesis plan and certainty", "")
    documents: tuple[tuple[DocumentKind, str, str], ...] = (
        ("synthesis_plan", "Synthesis plan", "synthesis-plan"),
        ("certainty", "Certainty assessment", "certainty"),
    )
    for kind, name, file in documents:
        versions = store.list_versions(kind)
        if not versions:
            doc.add(f"{name}: not run.")
            continue
        v = versions[-1]
        doc.add(f"{name}: version {doc.n(v, f'{file}.v{v:03d}.yaml', kind + '.version')}.")
        if kind == "synthesis_plan" and (approved := approved_plan(store)) is not None:
            a = approved.version
            after = ", after data extraction" if approved.after_extraction else ""
            report = store.read_latest("report")
            followed = report is not None and plan_version_of(report[1]) == a
            doc.add(
                ("Synthesis followed the approved version " if followed else "Approved: version ")
                + f"{doc.n(a, '../events.jsonl', 'synthesis_plan.approved')}, approved by "
                f"{_code(approved.by)} on {approved.time.date().isoformat()}{after}."
            )
    doc.add("")


def _costs(doc: _Doc, store: Store) -> None:
    doc.add("## Models, runtime and cost", "")
    costs = store.read("costs")
    src = "../costs.jsonl"
    if not costs:
        doc.add("No language model was called.", "")
        return
    doc.add(
        "| runtime | model | calls | tokens in | tokens out | USD |", "|---|---|---|---|---|---|"
    )
    groups: dict[tuple[str, str], list[CostRecord]] = defaultdict(list)
    for c in costs:
        groups[(c.runtime, c.model)].append(c)
    for (runtime, model), rows in sorted(groups.items()):
        key = f"model.{runtime}.{model}"
        doc.add(
            f"| {_code(runtime)} | {_code(model)} | {doc.n(len(rows), src, key + '.calls')} | "
            f"{doc.n(sum(r.tokens_in for r in rows), src, key + '.in')} | "
            f"{doc.n(sum(r.tokens_out for r in rows), src, key + '.out')} | "
            f"{doc.n(f'{sum(r.usd for r in rows):.4f}', src, key + '.usd')} |"
        )
    by_stage: dict[str, float] = defaultdict(float)
    for c in costs:
        by_stage[c.stage or "none"] += c.usd
    stages = ", ".join(
        f"{_code(s)} {doc.n(f'{usd:.4f}', src, 'stage.' + s)}"
        for s, usd in sorted(by_stage.items())
    )
    hashes = len({c.prompt_hash for c in costs})
    doc.add(
        "",
        f"Total: {doc.n(len(costs), src, 'calls')} calls, "
        f"USD {doc.n(f'{sum(c.usd for c in costs):.4f}', src, 'usd')}. By stage (USD): {stages}. "
        f"Distinct prompts: {doc.n(hashes, src, 'prompt_hashes')}; each call's prompt hash, model "
        "and tokens are in the cost log.",
        "",
    )
    changes = model_changes(costs)
    if changes:  # H13-12: a paper's methods must say when its model was not one model
        doc.add(
            "The provider moved a model name to another model during the review "
            "(from the cost log, which holds the name asked for and the model that answered):",
            "",
            *(
                f"- {_code(change.name)} ({_code(change.runtime)}): from {_code(change.before)} to "
                f"{_code(change.after)} on "
                f"{doc.n(change.time.date().isoformat(), src, f'model_change.{i}.date')}"
                + (f", during {_code(change.stage)}" if change.stage else "")
                + f", after {doc.n(change.calls_before, src, f'model_change.{i}.calls')} "
                f"{'call' if change.calls_before == 1 else 'calls'} answered by the earlier model."
                for i, change in enumerate(changes, start=1)
            ),
            "",
            "Work done before and after a change comes from different models.",
            "",
        )


AGENT_RUN_EVENT = "agent.run"
"""``literate.stages.base.AGENT_RUN``, the event every agent run leaves (not imported: stages
import the exports)."""

AGENT_ROLES: tuple[tuple[str, str], ...] = (
    ("scoping-agent", "drafting the protocol"),
    ("criteria-trial", "trying the draft criteria on uploaded papers"),
    ("query-agent", "drafting search queries"),
    ("snowball-agent", "choosing papers from references and citations"),
    (FILTER_AGENT, "screening titles and abstracts"),
    (GUIDE_AGENT, "drafting the screening guide"),
    (MODEL_CHECK_AGENT, "checking another model against the person's screening decisions"),
    (FULLTEXT_AGENT, "screening full texts"),
    (REVIEW_AGENT, "drafting extraction answers"),
    (APPRAISAL_AGENT, "drafting appraisal judgements"),
    ("synthesis-plan-agent", "drafting the synthesis plan"),
    ("certainty-agent", "drafting certainty ratings"),
    ("synthesis-agent", "drafting the report"),
    ("chat-agent", "answering questions in the project chat"),
)
"""Each agent's id in the event log and the role the methods name it by, in pipeline order. An id
not listed here is still reported, by its id, so no role the log holds is left out (#430)."""


def agent_roles(store: Store) -> dict[str, int]:
    """Completed agent runs per role id, read from the ``agent.run`` events, in pipeline order.

    The filter agent's runs at ``scoping`` are the criteria trial (``criteria-trial``). A run that
    did not complete produced nothing and is not a use.
    """
    runs: Counter[str] = Counter()
    for e in store.read("events"):
        if e.kind != AGENT_RUN_EVENT or e.data.get("stop_reason") != "completed" or not e.by:
            continue
        runs["criteria-trial" if (e.by, e.stage) == (FILTER_AGENT, "scoping") else e.by] += 1
    known = [role for role, _ in AGENT_ROLES]
    return {r: runs[r] for r in [*known, *sorted(set(runs) - set(known))] if runs[r]}


def _ai_statement(
    doc: _Doc,
    screening: dict[str, dict[str, int]],
    answers: int,
    appraised: int,
    roles: dict[str, int],
) -> None:
    doc.add("## Use of AI and its limits", "")
    names = dict(AGENT_ROLES)
    used = [
        f"{names.get(role, _code(role))} "
        f"(completed runs: {doc.n(n, '../events.jsonl', f'ai.role.{role}')})"
        for role, n in roles.items()
    ]
    doc.add(
        "Roles of the language-model agents, from the event log: "
        + ("; ".join(used) if used else "no completed agent run is in the log")
        + ".",
        "",
    )
    src = "../decisions.jsonl"
    made = [
        f"drafted screening decisions on {doc.n(c['agent'], src, f'ai.{stage}.agent')} papers at "
        + _code(stage)
        for stage, c in screening.items()
        if c
    ]
    if answers:
        made.append(f"gave {doc.n(answers, '../answers.jsonl', 'ai.answers')} extraction answers")
    if appraised:
        made.append(
            f"made {doc.n(appraised, '../appraisals.jsonl', 'ai.appraisals')} appraisal "
            "judgements no person reviewed"
        )
    unchecked = sum(c.get("unchecked", 0) for c in screening.values())
    doc.add(
        "A language-model agent run by Literate "
        + ("; ".join(made) if made else "made no decision that stands in this review")
        + ". The sections above say which decisions were the agent's and which a person made, "
        "checked, overturned or adjudicated. The agent is not a second human reviewer: a paper "
        "screened by one person was screened by that person and the agent, not by two people. "
        "Screening decisions that stand as the agent's with no person's check: "
        f"{doc.n(unchecked, src, 'ai.unchecked')}. Agreement and kappa are measured only on papers "
        "a person decided, and the agent's recall only against final decisions that people made "
        "or checked. Where a screening guide was adopted, the agent was taught by the reviewer it "
        "is compared with. The model's outputs can differ between runs; every call is logged with "
        "its model and prompt hash. The quote check matches text, not meaning. The authors are "
        "accountable for every decision and report this use of AI as the joint position "
        "statement on AI in evidence synthesis asks [2], under PRISMA 2020 items 8, 9 and 23c [1].",
        "",
    )


def methods(store: Store) -> tuple[str, dict[str, str]]:
    """``methods.md`` for ``store``, and each linked number by its key."""
    doc = _Doc()
    doc.add(
        "# Methods",
        "",
        f"Generated from the project log by Literate {_code(__version__)} at commit "
        f"{_code(git_commit())}. Every number links to the file it was computed from; the files "
        f"are in {AVAILABILITY_ZIP} (PRISMA 2020 item 27 [1]).",
        "",
    )
    _protocol(doc, store)
    _search(doc, store)
    screening = {stage: _screening(doc, store, stage) for stage in PHASES}
    _retrieval(doc, store)
    answers = _extraction(doc, store)
    appraised = _appraisal(doc, store)
    _synthesis(doc, store)
    _costs(doc, store)
    _ai_statement(doc, screening, answers, appraised, agent_roles(store))
    doc.add("## References", "", f"1. {PRISMA_2020}", f"2. {POSITION_STATEMENT}", "")
    return "\n".join(doc.lines), doc.numbers


# ---- the data bundle -----------------------------------------------------------------------------


def _entry(name: str) -> zipfile.ZipInfo:
    """A zip entry with a fixed time, so the same records give the same bundle."""
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def availability_zip(store: Store) -> bytes:
    """The data bundle: records, protocol versions, searches and reports, with a manifest."""
    entries, withheld = [], []
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for rel, data in store.layout_files((*BUNDLED, *BUNDLED_DIRS)):
            if rel == f"reports/{AVAILABILITY_ZIP}":
                continue
            entries.append(
                {"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            )
            archive.writestr(_entry(rel), data)
        for rel, data in store.layout_files(WITHHELD_DIRS):
            withheld.append(
                {
                    "path": rel,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "why": "uploaded file; may be copyrighted, so listed by hash only",
                }
            )
        manifest = {
            "project": store.slug,
            "literate_version": __version__,
            "git_commit": git_commit(),
            "files": entries,
            "withheld": withheld,
        }
        archive.writestr(
            _entry(MANIFEST),
            json.dumps(manifest, indent=2) + "\n",
        )
    return buffer.getvalue()


def export_methods(store: Store) -> list[str]:
    """Write ``reports/methods.md``, then ``reports/availability.zip`` (which holds it)."""
    text, _ = methods(store)
    store.write_report_artifact(METHODS_MD, text)
    store.write_report_artifact(AVAILABILITY_ZIP, availability_zip(store))
    return [METHODS_MD, AVAILABILITY_ZIP]
