"""The independent judge of the head-to-head eval: its prompts and the reading of its answers
(SPEC §6, #948, part 3 of #716).

The judge is a separate process on another model family (the runner comes in the next part). This
module only builds what it is asked and reads what it answers: pure functions, no model call, no
file written. The rubrics are the Markdown files in :mod:`literate.judge_rubrics` (shipped with the
package) with ``$name`` slots.

Blindness: no prompt says which text is the app's. The app's own spelling of its name, in any
text put before the judge, becomes a phrase any review might use (:func:`blind`); the published
review and the app's synthesis are called "A" and "B"; and every pair is asked in both orders
(:func:`pairwise_prompts`) so a preference for the first or the second position cancels out.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from importlib import resources
from string import Template
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

RUBRICS = "literate.judge_rubrics"
"""The package holding the rubric files."""

APP_NAME = re.compile(r"\b(?:Literate|LITERATE)\b")
"""The app's name as it writes it; the ordinary adjective ("computer-literate") is lower case."""
REDACTED = "this review"
"""What the app's name becomes: a phrase that reads naturally and marks no side (#948 review)."""
PAPER_CHARS = 11_000
"""The most characters of one paper's text put before the judge when it adjudicates."""
BATCH = 7
"""Papers per adjudication prompt."""
RATINGS = frozenset({"supported", "partly", "absent", "contradicted"})
"""The coverage rubric's ratings; any other counts as unrated."""
DIMENSIONS = ("coverage", "specificity", "groundedness", "balance", "organisation", "overall")


class JudgeError(Exception):
    """A rubric cannot be read, or the judge's answer cannot be read as the rubric asks."""


def rubric(name: str) -> Template:
    """The rubric ``literate/judge_rubrics/<name>.md`` as a template.

    Raises:
        JudgeError: the file cannot be read.
    """
    path = resources.files(RUBRICS).joinpath(f"{name}.md")
    try:
        return Template(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise JudgeError(f"cannot read the judge's rubric {name}.md: {exc}") from exc


def system_prompt() -> str:
    """The judge's system prompt."""
    return rubric("system").template.strip()


def blind(text: str) -> str:
    """``text`` with every mention of the app's name replaced, so the judge cannot tell whose
    text it reads."""
    return APP_NAME.sub(REDACTED, text)


def _fill(name: str, **slots: str) -> str:
    return rubric(name).substitute({k: blind(v) for k, v in slots.items()})


class ExtractionItem(BaseModel):
    """One free-text answer to rate: ``reference`` the review's, ``candidate`` the app's."""

    model_config = ConfigDict(frozen=True)

    id: str
    question: str
    reference: str
    candidate: str


def extraction_prompt(questions: Mapping[str, str], items: Sequence[ExtractionItem]) -> str:
    """The prompt rating each item's candidate against its reference; ``questions`` maps each
    question id to its text."""
    listed = "\n".join(f"- {q}: {text}" for q, text in questions.items())
    shown = [i.model_dump() for i in items]
    return _fill(
        "extraction", questions=listed, items=json.dumps(shown, indent=1, ensure_ascii=False)
    )


def nuggets_prompt(findings: str) -> str:
    """The prompt listing a published review's findings as atomic nuggets."""
    return _fill("nuggets", text=findings)


class Nugget(BaseModel):
    """One finding of the published review."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str
    importance: Literal["vital", "okay"]


def coverage_prompt(report: str, nuggets: Sequence[Nugget]) -> str:
    """The prompt asking which of the review's findings ``report`` states."""
    findings = json.dumps(
        [{"id": n.id, "text": n.text} for n in nuggets], indent=1, ensure_ascii=False
    )
    return _fill("coverage", report=report, findings=findings)


Side = Literal["app", "published"]


class PairwisePrompt(BaseModel):
    """One order of a blind pairwise comparison: which side is "A"."""

    model_config = ConfigDict(frozen=True)

    order: Literal["app_first", "published_first"]
    a: Side
    prompt: str


def pairwise_prompts(question: str, app: str, published: str) -> tuple[PairwisePrompt, ...]:
    """The comparison of the app's synthesis with the published one, asked in both orders."""
    orders: tuple[tuple[Literal["app_first", "published_first"], Side, str, str], ...] = (
        ("app_first", "app", app, published),
        ("published_first", "published", published, app),
    )
    return tuple(
        PairwisePrompt(order=order, a=side, prompt=_fill("pairwise", question=question, a=a, b=b))
        for order, side, a, b in orders
    )


def adjudication_prompts(
    question: str, criteria: str, papers: Sequence[str]
) -> list[tuple[int, str]]:
    """The prompts screening ``papers`` (each paper's text) blind, :data:`BATCH` to a prompt: the
    judge is told neither decision. Each prompt with the index of its first paper; papers are
    numbered from 1 across the prompts, and each text is cut at :data:`PAPER_CHARS`."""
    out = []
    for start in range(0, len(papers), BATCH):
        shown = [
            f"=== PAPER {start + i + 1} (first part shown) ===\n{text[:PAPER_CHARS]}"
            for i, text in enumerate(papers[start : start + BATCH])
        ]
        prompt = _fill(
            "adjudicate", question=question, criteria=criteria, papers="\n\n".join(shown)
        )
        out.append((start, prompt))
    return out


# --- reading the judge's answers ----------------------------------------------------------


def parse_answer(raw: str) -> Any:
    """The JSON object or array in the judge's answer (text around it ignored).

    Raises:
        JudgeError: the answer holds no JSON.
    """
    found = re.search(r"(\{.*\}|\[.*\])", raw, flags=re.S)
    if found is None:
        raise JudgeError(f"the judge answered no JSON: {raw[:200]!r}")
    try:
        return json.loads(found.group(1))
    except json.JSONDecodeError as exc:
        raise JudgeError(f"the judge's JSON cannot be read: {exc}") from exc


def _ratings(answer: Any, field: str = "ratings") -> dict[str, str]:
    """Each rated id's rating, from the answer's list ``field`` of ``{"id", "rating"}`` objects.

    Raises:
        JudgeError: no such list, or an id or rating that is not a string.
    """
    items = answer.get(field) if isinstance(answer, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise JudgeError(f"the judge's answer has no list {field!r}")
    out = {}
    for item in items:
        rid, rating = item.get("id"), item.get("rating")
        if not isinstance(rid, str) or not isinstance(rating, str):
            raise JudgeError(f"the judge's rating {item!r} has no string id and rating")
        out[rid] = rating
    return out


def extraction_counts(answer: Any, asked: Sequence[str]) -> dict[str, int]:
    """How many asked items the judge rated correct, partly and wrong, and how many it left
    unrated (an id it was not asked is ignored).

    Raises:
        JudgeError: the answer is not the shape the rubric asks for.
    """
    rated = _ratings(answer)
    counts = Counter(rated.get(i) for i in asked)
    return {
        "correct": counts["correct"],
        "partly": counts["partly"],
        "wrong": counts["wrong"],
        "unrated": len(asked) - counts["correct"] - counts["partly"] - counts["wrong"],
    }


def coverage_scores(answer: Any, nuggets: Sequence[Nugget]) -> dict[str, float | int | None]:
    """The share of the review's findings the report states (supported 1, partly 0.5), over all
    findings and over the vital ones, how many it contradicts, and how many the judge left
    unrated (counted as absent in the shares, so a caller can tell an incomplete answer from a
    report that states nothing).

    Raises:
        JudgeError: the answer is not the shape the rubric asks for.
    """
    rated = _ratings(answer)
    weight = {"supported": 1.0, "partly": 0.5}  # a rating outside RATINGS scores 0, unrated

    def share(ids: list[str]) -> float | None:
        return (
            round(sum(weight.get(rated.get(i) or "", 0.0) for i in ids) / len(ids), 3)
            if ids
            else None
        )

    return {
        "coverage_all": share([n.id for n in nuggets]),
        "coverage_vital": share([n.id for n in nuggets if n.importance == "vital"]),
        "contradicted": sum(rated.get(n.id) == "contradicted" for n in nuggets),
        "unrated": sum(rated.get(n.id) not in RATINGS for n in nuggets),
    }


def pairwise_winners(prompt: PairwisePrompt, answer: Any) -> dict[str, str]:
    """Each dimension's winner as ``app``, ``published`` or ``tie``, from one order's answer.

    Raises:
        JudgeError: a dimension is missing or its winner is not A, B or tie.
    """
    b: Side = "published" if prompt.a == "app" else "app"
    side = {"A": prompt.a, "B": b, "tie": "tie"}
    out = {}
    for d in DIMENSIONS:
        given = answer.get(d) if isinstance(answer, dict) else None
        winner = given.get("winner") if isinstance(given, dict) else None
        if not isinstance(winner, str) or winner not in side:
            raise JudgeError(f"the judge's answer gives no winner A, B or tie for {d!r}")
        out[d] = side[winner]
    return out
