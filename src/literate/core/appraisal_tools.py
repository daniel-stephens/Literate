"""Quality appraisal tool files: load and validate them (H8-5, contract C7).

A tool is a YAML file in ``literate/skills/appraisal/<tool>.yaml`` (``se-quality-2008`` and
``mmat-2018`` ship). It lists its answer options, each saying whether it ``needs_quote``; an option
that may stand on the paper not reporting something (MMAT's "Can't tell") needs none. A tool may
have screening questions, answered for every study, with ``stop_groups``: appraisal stops after
screening when every item of any group is answered other than ``pass_answer``. Its criteria are
either one flat list or grouped in study ``categories`` (MMAT); a category may ``requires`` others
and ``requires_one_of`` a set (MMAT's mixed methods study is also rated on its qualitative and one
quantitative component). Every file cites its source; no tool computes an overall score.
"""

from __future__ import annotations

from functools import cache
from importlib import resources
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

TOOLS_PACKAGE = "literate.skills"
TOOLS_FOLDER = "appraisal"
_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"


class AppraisalToolError(ValueError):
    """A tool file that does not exist or breaks the format; the message says which and why."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AnswerOption(_Strict):
    """One answer a criterion may get, and whether it must rest on a quote from the paper."""

    id: str = Field(pattern=_ID)
    label: str = Field(min_length=1)
    needs_quote: bool = Field(strict=True)


class Criterion(_Strict):
    """One question of the tool, paraphrased from its source."""

    id: str = Field(pattern=_ID)
    text: str = Field(min_length=1)
    domain: str | None = None
    guidance: str | None = None


class Screening(_Strict):
    """Questions answered for every study before its criteria."""

    items: tuple[Criterion, ...] = Field(min_length=1)
    stop_groups: tuple[tuple[str, ...], ...] = ()
    """Appraisal stops after screening when every item of any group is not the pass answer."""


class Category(_Strict):
    """A kind of study with its own criteria (MMAT's five categories)."""

    id: str = Field(pattern=_ID)
    name: str = Field(min_length=1)
    criteria: tuple[Criterion, ...] = Field(min_length=1)
    requires: tuple[str, ...] = ()
    requires_one_of: tuple[str, ...] = ()


class AppraisalTool(_Strict):
    """A loaded, validated tool file."""

    id: str = Field(pattern=_ID)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    overall_score: bool = Field(strict=True)
    answers: tuple[AnswerOption, ...] = Field(min_length=2)
    pass_answer: str
    screening: Screening | None = None
    criteria: tuple[Criterion, ...] = ()
    categories: tuple[Category, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> AppraisalTool:
        answers = [a.id for a in self.answers]
        if len(set(answers)) != len(answers):
            raise ValueError("answer ids must be unique")
        if self.pass_answer not in answers:
            raise ValueError(f"pass_answer {self.pass_answer!r} is not one of the answers")
        if self.overall_score:
            raise ValueError("overall_score must be false: each criterion is reported on its own")
        if bool(self.criteria) == bool(self.categories):
            raise ValueError("a tool has either criteria or categories, not both or neither")
        items = [c.id for c in self.all_items()]
        repeated = sorted({i for i in items if items.count(i) > 1})
        if repeated:
            raise ValueError(f"item ids must be unique across the tool: {repeated}")
        screening = {c.id for c in self.screening.items} if self.screening else set()
        for group in self.screening.stop_groups if self.screening else ():
            if not group or not set(group) <= screening:
                raise ValueError(f"stop group {list(group)} must name screening items")
        names = {c.id for c in self.categories}
        for category in self.categories:
            linked = (*category.requires, *category.requires_one_of)
            if not set(linked) <= names - {category.id}:
                raise ValueError(f"category {category.id!r} requires unknown categories")
        return self

    def all_items(self) -> list[Criterion]:
        """Screening items, then every criterion, in file order."""
        items = list(self.screening.items) if self.screening else []
        items += self.criteria
        for category in self.categories:
            items += category.criteria
        return items

    def answer(self, answer_id: str) -> AnswerOption:
        """The option ``answer_id`` (KeyError when the tool has none)."""
        return {a.id: a for a in self.answers}[answer_id]

    def category_problem(self, chosen: list[str]) -> str | None:
        """Why ``chosen`` is not a valid set of categories for one study, or ``None``.

        A tool without categories takes none. Otherwise one category is chosen, plus exactly
        what it requires: all of ``requires`` and one of ``requires_one_of``.
        """
        if not self.categories:
            return "this tool has no categories; give none" if chosen else None
        by_id = {c.id: c for c in self.categories}
        unknown = [c for c in chosen if c not in by_id]
        if unknown or not chosen or len(set(chosen)) != len(chosen):
            return f"choose categories from {sorted(by_id)}, each once"
        leads = [c for c in chosen if by_id[c].requires or by_id[c].requires_one_of]
        if not leads:
            return None if len(chosen) == 1 else "choose one category"
        lead = by_id[leads[0]]
        rest = set(chosen) - {lead.id}
        ones = rest & set(lead.requires_one_of)
        if (
            len(leads) > 1
            or rest - ones != set(lead.requires)
            or (lead.requires_one_of and len(ones) != 1)
        ):
            return (
                f"{lead.id} is chosen with {list(lead.requires)} and one of "
                f"{list(lead.requires_one_of)}"
            )
        return None

    def criteria_for(self, chosen: list[str]) -> list[tuple[str | None, Criterion]]:
        """The criteria a study in categories ``chosen`` is rated on, with their category."""
        if not self.categories:
            return [(None, c) for c in self.criteria]
        return [(cat.id, c) for cat in self.categories if cat.id in chosen for c in cat.criteria]

    def stops(self, screening: dict[str, str]) -> bool:
        """Whether screening answers ``screening`` (item id → answer) stop the appraisal."""
        if self.screening is None:
            return False
        return any(
            all(screening.get(item) != self.pass_answer for item in group)
            for group in self.screening.stop_groups
        )


def parse_tool(text: str, name: str) -> AppraisalTool:
    """Validate the YAML ``text`` of tool ``name``.

    Raises:
        AppraisalToolError: not YAML, breaks the format, or its id is not ``name``.
    """
    try:
        data: Any = yaml.safe_load(text)
        tool = AppraisalTool.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        detail = " ".join(str(exc).split())[:400]
        raise AppraisalToolError(f"appraisal tool {name!r} is invalid: {detail}") from exc
    if tool.id != name:
        raise AppraisalToolError(f"appraisal tool {name!r} has id {tool.id!r}; they must match")
    return tool


@cache
def load_tool(name: str) -> AppraisalTool:
    """The shipped tool ``name`` (a file name under ``skills/appraisal`` without ``.yaml``).

    Raises:
        AppraisalToolError: no such tool, or its file is invalid (with the reason).
    """
    if not name.replace("-", "").replace(".", "").isalnum():  # never a path
        raise AppraisalToolError(f"no appraisal tool named {name!r}")
    file = resources.files(TOOLS_PACKAGE).joinpath(TOOLS_FOLDER, f"{name}.yaml")
    if not file.is_file():
        raise AppraisalToolError(f"no appraisal tool named {name!r}")
    return parse_tool(file.read_text(encoding="utf-8"), name)
