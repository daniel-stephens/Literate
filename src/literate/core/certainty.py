"""Certainty of evidence per outcome, adapted from GRADE (H8-6, contract C9).

GRADE was built for health evidence. Literate rates certainty with GRADE **as Dybå & Dingsøyr
adapted it for software engineering**, and labels it "adapted" wherever it appears. Sources, as
read:

- Dybå T, Dingsøyr T. Empirical studies of agile software development: A systematic review.
  Information and Software Technology 50(9-10):833-859, 2008; section 5.2 "Strength of evidence"
  and Table 15 (p. 851). The authors grade the strength of evidence "high, moderate, low, or very
  low" from four elements, study design, study quality, consistency and directness; study design
  starts randomized experiments at high and observational studies at low, and the other elements
  move the grade. They name imprecise or sparse data and reporting bias as further reasons.
  Their ESEM 2008 paper ("Strength of evidence in systematic reviews in software engineering",
  pp. 178-187) discusses the same systems; its full text could not be reached, so the domains
  and grade names here follow the journal paper.
- Schünemann HJ et al. Chapter 14 of the Cochrane Handbook for Systematic Reviews of
  Interventions, version 6.5 (2024), sections 14.2.1-14.2.2: a domain usually lowers certainty
  by one level, a very serious problem by two, and nothing is rated below "very low".

What Literate computes: the starting level from the designs of the row's studies
(:func:`starting_level`, from ``studies.jsonl``), less one level per ``serious`` domain and two
per ``very_serious`` one, never below ``very_low`` (:func:`default_level`). Upgrading for a
strong association is left to a person's override, which carries a reason and who made it.
Risk of bias is ``not_assessed`` when the row's studies have no appraisal records; a downgrade
for it cites appraisal records.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from literate.core.appraisal import current, is_final, project_tool
from literate.core.models import utcnow
from literate.core.store_api import Store
from literate.core.studies import studies

Level = Literal["very_low", "low", "moderate", "high"]
LEVELS: tuple[Level, ...] = get_args(Level)
"""Lowest first; Table 15 of Dybå & Dingsøyr (2008) names the four grades."""
LEVEL_LABELS = {"high": "High", "moderate": "Moderate", "low": "Low", "very_low": "Very low"}
Domain = Literal["risk_of_bias", "consistency", "directness", "imprecision", "reporting_bias"]
DOMAINS: dict[str, str] = {
    "risk_of_bias": "Study quality (risk of bias)",
    "consistency": "Consistency",
    "directness": "Directness",
    "imprecision": "Imprecise or sparse data",
    "reporting_bias": "Reporting bias",
}
Rating = Literal["no_serious", "serious", "very_serious", "not_assessed"]
STEPS = {"no_serious": 0, "serious": 1, "very_serious": 2, "not_assessed": 0}
LABEL = "certainty adapted from GRADE (Dybå & Dingsøyr 2008)"

Text = Annotated[str, StringConstraints(min_length=1, max_length=2000, pattern=r"\S")]
_RANDOMIZED = re.compile(
    r"\brandomi[sz]ed\s+(controlled\s+)?(trial|experiment|study)\b|\brcts?\b", re.IGNORECASE
)
_UNRELATED = r"(?!inferiority\b|blind\w*\b|mask\w*\b|placebo\b)"
"""Words a negation may go with that say nothing about randomization: a "non-inferiority" or a
"non-blinded" randomized trial is still randomized."""
_DOUBTED = re.compile(
    # a negation before any word of randomization or "RCT", with up to five words between and no
    # punctuation: "not randomized", "quasi-random allocation", "not randomly assigned",
    # "no RCT", "not a prospective double-blind randomized trial"
    r"\b(non|not|no|never|quasi|pseudo|without|lacking|unclear)\b[\s-]*"
    rf"{_UNRELATED}(?:\w+[\s-]+){{0,5}}(random\w*|rcts?\b)"
    r"|\b(un|non|quasi|pseudo)random\w*"
    # "no blinding or randomization": the negation reaches past the word it stands before
    r"|\b(no|not|without|neither)\b[^,;:.()]*\b(or|nor)\s+random"
    # the experiment itself said not to have happened: "RCT not feasible"
    r"|\b(trial|experiment|study|rcts?)\s+(was\s+|were\s+)?not\s+(feasible|possible|conducted|done|used)\b"
    r"|\bquasi[\s-]*experiment"
    # the randomization itself doubted just after it is named: "randomization unclear",
    # "randomization procedure unclear", "randomization was not reported"
    r"|\brandomi[sz]ation(?:\s+(?!and\b|but\b|with\b)\w+){0,3}\s+"
    r"(unclear|not|absent|failed|inadequate|unreported|unknown|doubtful)\b",
    re.IGNORECASE,
)
"""The design's own randomization negated or called into doubt, anywhere in its text. It errs on
the careful side: a doubt makes the study count as not randomized, which starts the evidence low
with the reason shown, and a person can override that."""


def is_randomized(design: str) -> bool:
    """Whether ``design`` names a randomized experiment: it has a positive phrase
    (:data:`_RANDOMIZED`) and nowhere negates or doubts its randomization (:data:`_DOUBTED`).

    So "non-randomized trial", "RCT, participants not randomized", "randomized controlled trial
    (quasi-randomised)", "not a double-blind randomized trial" and "randomization unclear" are
    not randomized, while a negation about something else leaves the design randomized: "RCT, no
    blinding", "randomized controlled trial without a placebo arm", "non-inferiority randomized
    trial" (#420). The reading is by pattern: a wording it does not know can still be misread,
    and it is built to miss towards "not randomized"."""
    return bool(_RANDOMIZED.search(design)) and not _DOUBTED.search(design)


class CertaintyError(ValueError):
    """Agent output or an override that cannot be recorded; nothing was written."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DomainRating(_Frozen):
    """One domain of a row: a rating, its reason, and the appraisal records it rests on."""

    rating: Rating
    reason: Text
    appraisal_ids: tuple[str, ...] = ()


class Override(_Frozen):
    """A person's overall level for a row, replacing the computed default."""

    level: Level
    reason: Text
    by: str = Field(min_length=1)
    time: datetime = Field(default_factory=utcnow)


class CertaintyRow(_Frozen):
    """The certainty of one outcome: its finding, studies, domains and levels."""

    outcome_id: str = Field(pattern=r"^O[1-9]\d*$")
    finding: Text
    study_ids: tuple[str, ...] = Field(min_length=1)
    domains: dict[Domain, DomainRating]
    start: Level
    start_reason: str
    default: Level
    override: Override | None = None

    @model_validator(mode="after")
    def _domains(self) -> CertaintyRow:
        if missing := [d for d in DOMAINS if d not in self.domains]:
            raise ValueError(f"{self.outcome_id}: domains not rated: {missing}")
        for name, domain in self.domains.items():
            if domain.rating == "not_assessed" and name != "risk_of_bias":
                raise ValueError(f"{self.outcome_id}: only risk of bias may be not_assessed")
        rob = self.domains["risk_of_bias"]
        if STEPS[rob.rating] and not rob.appraisal_ids:
            raise ValueError(f"{self.outcome_id}: a risk-of-bias downgrade cites appraisals")
        return self

    @property
    def level(self) -> Level:
        """The row's certainty: the person's override, else the computed default."""
        return self.override.level if self.override else self.default


class Certainty(_Frozen):
    """A ``certainty`` version: one row per outcome, under an approved synthesis plan version."""

    plan_version: int = Field(ge=1)
    rows: tuple[CertaintyRow, ...] = Field(min_length=1)


def starting_level(designs: dict[str, str | None]) -> tuple[Level, str]:
    """The starting level of a body of studies from their designs, with the reason.

    Randomized experiments start at ``high`` and every other design at ``low`` (Dybå & Dingsøyr
    2008, section 5.2, p. 851); the body starts high only when every study is randomized. A study
    with no recorded design counts as not randomized, and the reason says so."""
    unknown = [s for s, d in designs.items() if d is None]
    randomized = [s for s, d in designs.items() if d is not None and is_randomized(d)]
    if designs and len(randomized) == len(designs):
        return "high", "every study is a randomized experiment"
    reason = f"{len(designs) - len(randomized)} of {len(designs)} studies are not randomized"
    if unknown:
        reason += f" (no design recorded for {', '.join(unknown)})"
    return "low", reason


def default_level(start: Level, domains: dict[Domain, DomainRating]) -> Level:
    """``start`` lowered one level per serious domain and two per very serious one, never below
    ``very_low`` (Cochrane Handbook v6.5, sections 14.2.1-14.2.2)."""
    steps = sum(STEPS[d.rating] for d in domains.values())
    return LEVELS[max(0, LEVELS.index(start) - steps)]


def appraisal_index(store: Store) -> dict[str, str]:
    """Every current appraisal record a person confirmed or made, as ``{record id: study id}``;
    empty when the review type does not appraise."""
    if store.settings.appraisal_tool is None:
        return {}
    now = current(store, project_tool(store))
    return {r.id: s for s, items in now.items() for r in items.values() if is_final(r)}


def output_schema() -> dict[str, Any]:
    """What the certainty agent submits: one row per outcome with every domain rated."""
    text = {"type": "string", "minLength": 1, "maxLength": 2000, "pattern": r"\S"}
    domain: dict[str, Any] = {
        "type": "object",
        "properties": {
            "rating": {"enum": [r for r in get_args(Rating) if r != "not_assessed"]},
            "reason": text,
            "appraisal_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["rating", "reason"],
        "additionalProperties": False,
    }
    rob_domain: dict[str, Any] = copy.deepcopy(domain)
    rob_domain["properties"]["rating"] = {"enum": list(get_args(Rating))}
    row = {
        "type": "object",
        "properties": {
            "outcome_id": {"type": "string", "pattern": r"^O[1-9]\d*$"},
            "finding": text,
            "study_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "domains": {
                "type": "object",
                "properties": {d: domain if d != "risk_of_bias" else rob_domain for d in DOMAINS},
                "required": list(DOMAINS),
                "additionalProperties": False,
            },
        },
        "required": ["outcome_id", "finding", "study_ids", "domains"],
        "additionalProperties": False,
    }
    rows = {"type": "array", "minItems": 1, "items": row}
    return {"type": "object", "properties": {"rows": rows}, "required": ["rows"]}


def handles(prefix: str, ids: list[str]) -> dict[str, str]:
    """Short handles for ``ids``, in order: ``{"S1": ids[0], ...}``. The certainty agent cites
    studies and appraisal records by these, since a small model miscopies 32-hex record ids
    (H8-14); :func:`resolve_handles` maps them back before anything is checked or stored."""
    return {f"{prefix}{n}": real for n, real in enumerate(dict.fromkeys(ids), start=1)}


_HANDLE = re.compile(r"\b[SA][1-9]\d*\b")
_CITED = re.compile(
    r"\b(table|figure|fig\.|appendix|supplement(ary)?|section|listing|algorithm)\s*$",
    re.IGNORECASE,
)
"""Words before ``S1`` or ``A1`` that make it a label in a paper, not a handle."""


def resolve_handles(output: Any, names: dict[str, str], words: dict[str, str] | None = None) -> Any:
    """``output`` with every handle in ``names`` replaced by the real id in ``study_ids`` and
    ``appraisal_ids``, and every handle in ``words`` (default ``names``) replaced as a whole word
    in the finding and the reasons, so prose can name a record readably. Real ids and anything
    else pass through unchanged."""
    words = names if words is None else words
    if not isinstance(output, dict) or not isinstance(output.get("rows"), list):
        return output

    def text(value: Any) -> Any:
        if not isinstance(value, str):
            return value

        def swap(m: re.Match[str]) -> str:
            if _CITED.search(value[: m.start()]):  # "Table S1" names the paper's own table
                return m.group(0)
            return words.get(m.group(0), m.group(0))

        return _HANDLE.sub(swap, value)

    def ids(values: Any) -> Any:
        if not isinstance(values, list):
            return values
        return [names.get(v, v) if isinstance(v, str) else v for v in values]

    out = copy.deepcopy(output)
    for row in out["rows"]:
        if not isinstance(row, dict):
            continue
        row["finding"] = text(row.get("finding"))
        row["study_ids"] = ids(row.get("study_ids"))
        for domain in (row.get("domains") or {}).values():
            if isinstance(domain, dict):
                domain["reason"] = text(domain.get("reason"))
                if "appraisal_ids" in domain:
                    domain["appraisal_ids"] = ids(domain["appraisal_ids"])
    return out


def _allowed(reals: list[str], names: dict[str, str], what: str) -> dict[str, Any]:
    """An ``enum`` of ``reals`` and their handles in ``names``, whose correction names the
    handles (or the real ids when there are none). Real ids stay accepted, but a wrong one is
    told to use a handle: handles are what the agent was shown."""
    own = [h for h, r in names.items() if r in reals]
    shown = ", ".join(own or reals)
    return {"enum": own + sorted(reals), "$comment": f"cite {what} by one of: {shown}"}


def output_rules(
    outcome_ids: list[str],
    study_ids: list[str],
    appraisals: dict[str, str],
    names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Rules checked after the schema, so a breach gets a correction turn: one row per outcome,
    known studies; risk of bias ``not_assessed`` when there are no appraisal records and rated
    when there are; a downgrade citing at least one known record; and the study of every cited
    record among the row's studies. ``names`` are the handles (:func:`handles`) shown to the
    agent; a handle or the real id is accepted wherever an id is."""
    from literate.core.synthesis import _one_each

    names = names or {}
    back = {r: h for h, r in names.items()}
    rob: dict[str, Any]
    # One rule for every row: rated whenever the project has any appraisal record. The final check
    # (certainty_from_output) asks per row; the two agree because the appraisal gate requires
    # every included study appraised before synthesis, so a row's studies all have records (#420).
    if not appraisals:
        rob = {"properties": {"rating": {"const": "not_assessed"}}}
    else:
        rob = {
            "properties": {
                "rating": {"enum": ["no_serious", "serious", "very_serious"]},
                "appraisal_ids": {"items": _allowed(list(appraisals), names, "appraisal records")},
            },
            "if": {"properties": {"rating": {"enum": ["serious", "very_serious"]}}},
            "then": {
                "required": ["appraisal_ids"],
                "properties": {"appraisal_ids": {"minItems": 1}},
            },
        }
    by_study: dict[str, list[str]] = {}
    for record, study in appraisals.items():
        by_study.setdefault(study, []).append(record)
    items: dict[str, Any] = {
        "properties": {
            "outcome_id": {
                "enum": outcome_ids,
                "$comment": f"rate only these outcomes: {', '.join(outcome_ids)}",
            },
            "study_ids": {"items": _allowed(study_ids, names, "studies")},
            "domains": {"properties": {"risk_of_bias": rob}},
        }
    }
    if by_study:  # citing a record of study S puts S among the row's studies
        items["allOf"] = [
            {
                "if": {
                    "properties": {
                        "domains": {
                            "properties": {
                                "risk_of_bias": _cites(ids + [back[i] for i in ids if i in back])
                            }
                        }
                    }
                },
                "then": {
                    "properties": {
                        "study_ids": {
                            "contains": {
                                "$comment": (  # the correction the agent reads
                                    f"cites an appraisal of {back.get(study, study)}; "
                                    f"list {back.get(study, study)} in study_ids"
                                ),
                                "enum": [x for x in (back.get(study), study) if x],
                            }
                        }
                    },
                },
            }
            for study, ids in sorted(by_study.items())
        ]
    return {
        "type": "object",
        "properties": {"rows": _one_each(outcome_ids, "outcome_id", items, "rate")},
    }


def _cites(ids: list[str]) -> dict[str, Any]:
    """A schema matching a risk-of-bias rating that cites any of ``ids``."""
    return {
        "required": ["appraisal_ids"],
        "properties": {"appraisal_ids": {"contains": {"enum": sorted(ids)}}},
    }


def certainty_from_output(
    output: Any,
    store: Store,
    plan_version: int,
    outcome_ids: list[str],
    appraisals: dict[str, str],
) -> Certainty:
    """The agent's output as a :class:`Certainty`, rows in outcome order, levels computed in code.

    Raises:
        CertaintyError: a missing, unknown or repeated outcome; an unknown study; risk of bias
            rated without appraisal records of the row's studies, ``not_assessed`` while they
            exist, or citing a record of another study.
    """
    designs = {s.study_id: s.design for s in studies(store).values()}
    raw = {r["outcome_id"]: r for r in output.get("rows", [])}
    if sorted(raw) != sorted(outcome_ids) or len(raw) != len(output.get("rows", [])):
        raise CertaintyError(f"rate each outcome exactly once: {outcome_ids}")
    rows = []
    for oid in outcome_ids:
        item = raw[oid]
        ids = tuple(dict.fromkeys(item["study_ids"]))
        if unknown := [s for s in ids if s not in designs]:
            raise CertaintyError(f"{oid}: unknown studies {unknown}")
        domains = {k: DomainRating.model_validate(v) for k, v in item["domains"].items()}
        rob = domains["risk_of_bias"]
        own = {a for a, s in appraisals.items() if s in ids}
        if not own and rob.rating != "not_assessed":
            raise CertaintyError(f"{oid}: no appraisal records, so risk of bias is not_assessed")
        if own and rob.rating == "not_assessed":
            raise CertaintyError(f"{oid}: the studies are appraised; rate risk of bias")
        if strangers := [a for a in rob.appraisal_ids if a not in own]:
            raise CertaintyError(f"{oid}: {strangers} are not appraisals of the row's studies")
        start, why = starting_level({s: designs[s] for s in ids})
        try:
            rows.append(
                CertaintyRow(
                    outcome_id=oid,
                    finding=item["finding"],
                    study_ids=ids,
                    domains=domains,
                    start=start,
                    start_reason=why,
                    default=default_level(start, domains),
                )
            )
        except ValueError as exc:
            raise CertaintyError(" ".join(str(exc).split())[:300]) from exc
    return Certainty(plan_version=plan_version, rows=tuple(rows))


def to_yaml(certainty: Certainty) -> str:
    """``certainty`` as the YAML of a ``certainty`` version."""
    return yaml.safe_dump(certainty.model_dump(mode="json"), sort_keys=False, allow_unicode=True)


def latest(store: Store) -> tuple[int, Certainty] | None:
    """The newest ``certainty`` version and its document, or ``None``."""
    found = store.read_latest("certainty")
    if found is None:
        return None
    return found[0], Certainty.model_validate(yaml.safe_load(found[1]))


def with_override(
    certainty: Certainty, outcome_id: str, level: Level | None, reason: str, by: str
) -> Certainty:
    """``certainty`` with a person's override of one row's level (checked by the model);
    ``level=None`` clears it, back to the computed default (the caller records the reason).

    Raises:
        CertaintyError: no row for ``outcome_id``, or a blank reason.
    """
    if outcome_id not in {r.outcome_id for r in certainty.rows}:
        raise CertaintyError(f"no certainty row for {outcome_id}")
    if not reason.strip():
        raise CertaintyError("an override needs a reason")
    override = None
    if level is not None:
        override = Override(level=level, reason=" ".join(reason.split()), by=by)
    rows = tuple(
        r.model_copy(update={"override": override}) if r.outcome_id == outcome_id else r
        for r in certainty.rows
    )
    return certainty.model_copy(update={"rows": rows})


def summary_of_findings(certainty: Certainty, version: int, names: dict[str, str]) -> list[str]:
    """The report's summary-of-findings table (Markdown lines) for ``certainty`` version
    ``version``; ``names`` maps outcome ids to names. The line naming the version is what
    :func:`report_version_of` reads back."""

    def cell(text: str) -> str:
        from literate.core.synthesis import _plain

        return _plain(text).replace("|", "\\|")

    lines = [
        f"## Summary of findings ({LABEL})",
        "",
        f"*Ratings from certainty v{version}, under synthesis plan v{certainty.plan_version}.*",
        "",
        "| Outcome | Finding | Studies | Start | Downgraded for | Certainty (adapted) |",
        "|---|---|---|---|---|---|",
    ]
    for row in certainty.rows:
        down = [
            f"{DOMAINS[d].lower()} (-{STEPS[r.rating]})"
            for d, r in row.domains.items()
            if STEPS[r.rating]
        ]
        if row.domains["risk_of_bias"].rating == "not_assessed":
            down.append("risk of bias not assessed")
        level = LEVEL_LABELS[row.level]
        if row.override is not None:
            level += f" (set by {cell(row.override.by)}: {cell(row.override.reason)})"
        name = names.get(row.outcome_id, row.outcome_id)
        lines.append(
            f"| {row.outcome_id}. {cell(name)} | {cell(row.finding)} | {len(row.study_ids)} | "
            f"{LEVEL_LABELS[row.start]} ({cell(row.start_reason)}) | "
            f"{cell('; '.join(down) or 'none')} | {level} |"
        )
    return lines


def report_version_of(report: str) -> int | None:
    """The certainty version a rendered report's summary of findings came from, if any."""
    match = re.search(r"Ratings from certainty v(\d+),", report)
    return int(match.group(1)) if match else None
