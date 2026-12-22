"""Route group H10-4e (``docs/port/routes.md``): a person's answers, their verification of the
agent's answers, and their notes on a paper.

The logic of these routes, for both servers: the FastAPI app (:mod:`literate.api.app`) and the
Django server (``literate_server.routes.answers``) each wrap these functions in their own route
declarations. Nothing here imports a web framework; errors are the exceptions
:data:`~literate.api.context.ERROR_STATUS` maps to a status. Writes hold the project's write lock
(``ctx.writing``); reading a note takes no lock. A NUL in an answer or a note is refused (422)
on both servers before the lock is taken: Postgres cannot store it, and refusing it there only,
row by row, would keep the rows of a batch before the one that holds it.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from literate.api.context import ApiContext, InputError
from literate.api.gather import paper_of
from literate.api.projects import HumanAction
from literate.core.nul import contains_nul


class AnswerRow(BaseModel):
    """One answer by a person: found with a quote and page, or not reported."""

    paper: str
    question: str
    found: bool = True
    answer: str = ""
    quote: str | None = None
    page: int | None = None


class Answers(HumanAction):
    """Body of ``POST /answers``: like ``literate answer --answer`` / ``--not-reported``."""

    rows: list[AnswerRow] = Field(min_length=1, max_length=1000)


class Verify(HumanAction):
    """Body of ``POST /answers/verify``: like ``literate answer --verify``."""

    paper: str
    question: str


class Note(HumanAction):
    """Body of ``PUT /notes/{paper}``: like ``literate note``."""

    text: str = Field(max_length=100_000)


def answer(ctx: ApiContext, slug: str, body: Answers) -> dict[str, Any]:
    """``POST /answers``: record a person's own answers (quote-checked), like ``literate
    answer``."""
    rows = [(r.paper, r.question, r.found, r.answer, r.quote, r.page) for r in body.rows]
    _refuse_nul(rows, "an answer")
    with ctx.writing(slug):
        answers = ctx.flow(slug).answer(rows, by=body.by)
    return {"recorded": [a.model_dump(mode="json") for a in answers]}


def verify(ctx: ApiContext, slug: str, body: Verify) -> dict[str, Any]:
    """``POST /answers/verify``: verify the agent's current answer as the person's, like
    ``literate answer --verify``."""
    with ctx.writing(slug):
        record = ctx.flow(slug).verify(body.paper, body.question, by=body.by)
    return {"recorded": record.model_dump(mode="json")}


def read_note(ctx: ApiContext, slug: str, paper: str) -> dict[str, Any]:
    """``GET /notes/{paper}``: the person's note for ``paper`` (``text`` is ``None`` when there
    is none); 404 for a paper not in the library."""
    store = ctx.store(slug)
    paper_of(store, paper)
    return {"paper_id": paper, "text": store.read_note(paper)}


def write_note(ctx: ApiContext, slug: str, paper: str, body: Note) -> dict[str, Any]:
    """``PUT /notes/{paper}``: write the person's note for ``paper``, like ``literate note``."""
    _refuse_nul(body.text, "the note")
    with ctx.writing(slug):
        ctx.flow(slug).write_note(paper, body.text, by=body.by)
    return {"paper_id": paper, "note": f"notes/{paper}.md"}


def _refuse_nul(value: object, what: str) -> None:
    """422 for a NUL anywhere in ``value``, before the lock is taken or anything is written."""
    if contains_nul(value):
        raise InputError(f"{what} contains a NUL character, which cannot be stored")
