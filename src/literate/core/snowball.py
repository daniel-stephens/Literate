"""The snowball draft: candidates found by citation lookups and the agent's selection (SPEC §3.8).

The snowball step at ``gather.snowball`` writes ``searches/snowball.vNNN.yaml``. Code fills in the
lookups (search run ids) and the candidates: records that are not in the library yet, each with the
seed papers, directions and sources that found it. The agent fills in only ``selected`` (candidate
ids, each with a reason), which :func:`selection_from_output` checks against the candidates.
Approving the checkpoint adds the selection to the library (H2-6c).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

MAX_REASON = 500
MAX_NOTES = 1000
MAX_SELECTED = 300
"""Most candidates one draft may select (the number shown to the agent)."""
MAX_ABSTRACT = 300
"""Characters of a candidate's abstract kept in the draft and shown to the agent."""
MAX_PROBLEMS = 5
"""Most distinct reasons of failed lookups a draft lists."""
_ERROR_CHARS = 300

Reason = Annotated[str, StringConstraints(min_length=1, max_length=MAX_REASON, pattern=r"\S")]
Notes = Annotated[str, StringConstraints(min_length=1, max_length=MAX_NOTES, pattern=r"\S")]


class SnowballError(ValueError):
    """A snowball file or agent output that cannot be read."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FoundBy(_Frozen):
    """One lookup that returned a candidate."""

    seed: str
    """The library paper looked up."""
    direction: Literal["references", "citations"]
    database: str
    run_id: str


class Candidate(_Frozen):
    """A paper the lookups found that is not in the library yet."""

    id: str
    title: str
    year: int | None = None
    doi: str | None = None
    venue: str | None = None
    found_by: tuple[FoundBy, ...] = Field(min_length=1)
    shown: bool = True
    """Whether the agent saw it (only the first candidates are shown)."""
    abstract: Annotated[str, StringConstraints(max_length=MAX_ABSTRACT + 1)] | None = None
    """The first :data:`MAX_ABSTRACT` characters of the abstract, ``…`` added when cut."""


class LookupCounts(_Frozen):
    """How the lookups of one draft ended, by :class:`~literate.core.models.SearchRun` status."""

    ok: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    skipped: int = Field(default=0, ge=0)

    @property
    def total(self) -> int:
        """All lookups."""
        return self.ok + self.failed + self.skipped


class Selection(_Frozen):
    """A candidate the agent proposes for the library, and why."""

    id: str
    reason: Reason


class SnowballDraft(_Frozen):
    """A whole snowball version: what ``snowball.vNNN.yaml`` holds."""

    protocol_version: int = Field(ge=1)
    lookups: tuple[str, ...] = ()
    """Search run ids of every lookup, in the order they ran."""
    lookup_counts: LookupCounts = LookupCounts()
    lookup_problems: tuple[Annotated[str, StringConstraints(max_length=MAX_REASON)], ...] = Field(
        default=(), max_length=MAX_PROBLEMS
    )
    """Distinct reasons of failed lookups, the first :data:`MAX_PROBLEMS`."""
    candidates: tuple[Candidate, ...] = ()
    selected: tuple[Selection, ...] = ()
    notes: Notes | None = None

    @model_validator(mode="after")
    def _selection_is_of_candidates(self) -> SnowballDraft:
        if self.lookup_counts.total != len(self.lookups):
            raise ValueError("lookup_counts must add up to the number of lookups")
        ids = [c.id for c in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("candidate ids must be unique")
        chosen = [s.id for s in self.selected]
        if len(set(chosen)) != len(chosen):
            raise ValueError("a candidate can be selected once")
        shown = {c.id for c in self.candidates if c.shown}
        unknown = [i for i in chosen if i not in shown]
        if unknown:
            raise ValueError(
                f"selected ids that are not shown candidates: {', '.join(unknown[:5])}"
            )
        return self


def draft_to_yaml(draft: SnowballDraft) -> str:
    """``draft`` as YAML, keys in model order; :func:`draft_from_yaml` reverses it."""
    return yaml.safe_dump(
        draft.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
    )


def draft_from_yaml(text: str) -> SnowballDraft:
    """Parse a snowball file.

    Raises:
        SnowballError: not YAML, or the content breaks the model.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SnowballError(f"snowball draft is not valid YAML: {_short(exc)}") from exc
    try:
        return SnowballDraft.model_validate(data)
    except ValidationError as exc:
        raise SnowballError(f"invalid snowball draft: {_short(exc)}") from exc


def _short(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= _ERROR_CHARS else text[: _ERROR_CHARS - 1] + "…"


SNOWBALL_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "selected": {
            "type": "array",
            "maxItems": MAX_SELECTED,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 128},
                    "reason": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_REASON,
                        "pattern": r"\S",
                    },
                },
                "required": ["id", "reason"],
                "additionalProperties": False,
            },
        },
        "notes": {"type": "string", "minLength": 1, "maxLength": MAX_NOTES, "pattern": r"\S"},
    },
    "required": ["selected"],
    "additionalProperties": False,
}
"""What the snowball agent submits; :func:`selection_from_output` checks the ids (JSON schema
cannot say "one of these ids" for a list this long, or "each id once")."""


def selection_from_output(output: Any, draft: SnowballDraft) -> SnowballDraft:
    """``draft`` with the agent's selection and notes.

    Raises:
        SnowballError: the output breaks the schema, names an id that is not a shown candidate,
            or names one twice.
    """
    try:
        jsonschema.validate(output, SNOWBALL_OUTPUT_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise SnowballError(f"invalid snowball output: {_short(exc)}") from exc
    try:
        return SnowballDraft.model_validate(
            {
                **draft.model_dump(),
                "selected": output["selected"],
                "notes": output.get("notes"),
            }
        )
    except ValidationError as exc:
        raise SnowballError(f"invalid snowball output: {_short(exc)}") from exc
