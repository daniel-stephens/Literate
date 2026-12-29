"""Directions a review could take, for a person who does not yet know what they want (H1-6).

Before a protocol is drafted, the scoping agent may propose a few directions: each a review
question, what it would find, who it helps and how wide it is, with a search query the person
could start from. A directions version (``protocol/directions.vNNN.yaml``) is advice: choosing
one starts a normal scoping draft with it; nothing here moves the stage.

Until #974 code ran each direction's query once on a database as a pilot (:class:`Pilot`: a rough
paper count and example papers). The connectors were taken out on 2026-12-28: a new direction has
no pilot, and a direction stored with one still loads, its pilot read as it was written.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import jsonschema
import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

MIN_DIRECTIONS = 2
MAX_DIRECTIONS = 4
MAX_EXAMPLES = 3
MAX_ABSTRACT = 600

Text = Annotated[str, StringConstraints(min_length=1, max_length=1000, pattern=r"\S")]
Scope = Literal["narrow", "medium", "broad"]


class DirectionsError(ValueError):
    """A directions file or agent output that cannot be read."""


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Example(_Frozen):
    """A paper a pilot search found, as the database gave it (stored before #974)."""

    id: str
    title: str
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    url: str | None = None
    abstract: str | None = None
    """The first :data:`MAX_ABSTRACT` characters, ``…`` added when cut."""


class Pilot(_Frozen):
    """One search for a direction's query: total hits and first papers, or why it did not run.

    Only in directions stored before #974, which took the pilot searches out: read, never written.
    """

    database: str | None = None
    total: int | None = Field(default=None, ge=0)
    examples: tuple[Example, ...] = Field(default=(), max_length=MAX_EXAMPLES)
    reason: str | None = None


class Direction(_Frozen):
    """One direction the review could take."""

    id: str = Field(pattern=r"^D[1-9]$")
    title: Annotated[str, StringConstraints(min_length=1, max_length=120, pattern=r"\S")]
    review_question: Text
    finds: Text
    """What a review in this direction would find out."""
    helps: Text
    """Who it would be useful for, and why."""
    scope: Scope
    query: Annotated[str, StringConstraints(min_length=1, max_length=500, pattern=r"\S")]
    pilot: Pilot | None = None
    """The pilot search of a direction stored before #974; ``None`` in every new direction."""


class Directions(_Frozen):
    """A whole directions version: what ``directions.vNNN.yaml`` holds."""

    request: str = ""
    """What the person asked for, as they put it."""
    directions: tuple[Direction, ...] = Field(min_length=MIN_DIRECTIONS, max_length=MAX_DIRECTIONS)
    notes: Text | None = None


_TEXT: dict[str, Any] = {"type": "string", "minLength": 1, "maxLength": 1000, "pattern": r"\S"}

DIRECTIONS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "directions": {
            "type": "array",
            "minItems": MIN_DIRECTIONS,
            "maxItems": MAX_DIRECTIONS,
            "items": {
                "type": "object",
                "properties": {
                    "title": {**_TEXT, "maxLength": 120},
                    "review_question": _TEXT,
                    "finds": _TEXT,
                    "helps": _TEXT,
                    "scope": {"type": "string", "enum": ["narrow", "medium", "broad"]},
                    "query": {**_TEXT, "maxLength": 500},
                },
                "required": ["title", "review_question", "finds", "helps", "scope", "query"],
                "additionalProperties": False,
            },
        },
        "notes": _TEXT,
    },
    "required": ["directions"],
    "additionalProperties": False,
}
"""What the explore agent submits; :func:`directions_from_output` numbers them ``D1…``."""


def directions_from_output(output: Any, request: str) -> Directions:
    """The agent's output as :class:`Directions` (no pilots: none is run since #974).

    Raises:
        DirectionsError: the output breaks :data:`DIRECTIONS_OUTPUT_SCHEMA` or the model.
    """
    try:
        jsonschema.validate(output, DIRECTIONS_OUTPUT_SCHEMA)
    except jsonschema.ValidationError as exc:
        raise DirectionsError(f"invalid explore output: {exc.message}") from exc
    data = {
        "request": request,
        "directions": [
            {"id": f"D{n}", **direction} for n, direction in enumerate(output["directions"], 1)
        ],
        "notes": output.get("notes"),
    }
    return _validate(data)


def directions_to_yaml(directions: Directions) -> str:
    """``directions`` as YAML; :func:`directions_from_yaml` reverses it."""
    return yaml.safe_dump(
        directions.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
    )


def directions_from_yaml(text: str) -> Directions:
    """Parse a directions file.

    Raises:
        DirectionsError: not YAML, or the content breaks the model.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise DirectionsError(f"directions are not valid YAML: {exc}") from exc
    return _validate(data)


def _validate(data: Any) -> Directions:
    try:
        return Directions.model_validate(data)
    except ValidationError as exc:
        raise DirectionsError(f"invalid directions: {exc.errors()[0]['msg']}") from exc


def draft_request(direction: Direction) -> str:
    """The request a scoping draft gets when the person chooses ``direction``."""
    return (
        f"Draft the protocol for this direction ({direction.title}).\n"
        f"Review question: {direction.review_question}\n"
        f"It should find: {direction.finds}\n"
        f"Useful for: {direction.helps}\n"
        f"Scope: {direction.scope}\n"
        f"Suggested search query: {direction.query}"
    )
