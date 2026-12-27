"""Running the head-to-head eval's independent judge on a result (SPEC §6, #927, part 3 of #716).

The judge is a separate process on another model family: the ``claude`` CLI, run as the Reviewer
is (``claude -p``, no tools, no settings, no session), from an empty folder. Its prompts are
:mod:`literate.eval_judge`'s, blind to whose text is whose. Without the CLI, or without what a
measure needs, the measure is reported as not measured, with the reason; nothing is guessed.

- ``extract`` results: the free-text answers rated against the review's (``extraction``), the
  report's coverage of the review's findings (``coverage``, from the key's ``nuggets.yaml``) and a
  blind comparison of the report with the review's own findings, in both orders (``pairwise``,
  from the key's ``findings.md``).
- ``screen`` results: a blind adjudication of a seeded sample of full-text disagreements and
  agreements (``adjudication``), the judge told neither decision.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from literate.core.flow import ProjectFlow
from literate.core.protocol import protocol_from_yaml
from literate.eval_headtohead import KEPT, HeadToHeadResult, load_key
from literate.eval_headtohead_extract import ExtractResult
from literate.eval_judge import (
    BATCH,
    ExtractionItem,
    JudgeError,
    Nugget,
    adjudication_prompts,
    coverage_prompt,
    coverage_scores,
    extraction_counts,
    extraction_prompt,
    pairwise_prompts,
    pairwise_winners,
    parse_answer,
    system_prompt,
)
from literate.evaluation import EvalError, load_protocol, paper_id_for

JUDGE_CLI = "claude"
JUDGE_MODEL = "opus"
TIMEOUT_S = 1500
NO_CLI = "not measured: the judge's CLI (claude) is not installed"
SAMPLE = {"fp": 12, "tp": 4, "tn": 4}
"""Adjudication sample per group; every missed include (fn) is added."""
SEED = 7

KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY")
"""Left out of the judge's environment, so it runs on the CLI's own sign-in and never bills an API
key that a ``.env`` happens to hold."""


class JudgeAnswer(BaseModel):
    """One answer of the judge, with what it says about the call."""

    model_config = ConfigDict(frozen=True)

    text: str
    model: str | None = None
    """The model that answered, as the CLI resolved it (``opus`` is an alias that moves)."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


Judge = Callable[[str, str], "str | JudgeAnswer"]
"""Ask the judge: ``(system prompt, prompt)`` to its answer (a fake may give the text alone)."""


class JudgeCall(BaseModel):
    """One call of the judge, kept so a judged number can be audited without asking again."""

    model_config = ConfigDict(frozen=True)

    prompt_sha256: str
    answer: str
    """The judge's whole raw answer: its per-item ratings and reasons."""
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


def _cli_answer(stdout: str) -> JudgeAnswer:
    """Read ``claude -p --output-format json``: the answer's text, the model and the usage."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise JudgeError(f"the judge's CLI printed no JSON: {stdout.strip()[:200]}") from exc
    if isinstance(data, dict) and data.get("is_error"):
        raise JudgeError(f"the judge's CLI reported an error: {str(data.get('result'))[:200]}")
    if not isinstance(data, dict) or not isinstance(data.get("result"), str):
        raise JudgeError("the judge's CLI printed no 'result'")
    found = data.get("usage")
    usage: dict[str, Any] = found if isinstance(found, dict) else {}
    models = data.get("modelUsage")
    tokens_in = sum(
        v
        for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        if isinstance(v := usage.get(k), int)
    )
    cost = data.get("total_cost_usd")
    return JudgeAnswer(
        text=data["result"],
        model=", ".join(sorted(models)) if isinstance(models, dict) and models else None,
        input_tokens=tokens_in if usage else None,
        output_tokens=usage.get("output_tokens")
        if isinstance(usage.get("output_tokens"), int)
        else None,
        cost_usd=float(cost) if isinstance(cost, int | float) else None,
    )


def claude_judge(model: str = JUDGE_MODEL) -> Judge | None:
    """The ``claude`` CLI as the judge, or ``None`` when it is not installed. The prompt goes on
    standard input (no argument length limit, and nothing else is read from it); the CLI runs from
    an empty folder without the API keys of :data:`KEY_VARS`."""
    cli = shutil.which(JUDGE_CLI)
    if cli is None:
        return None

    def ask(system: str, prompt: str) -> JudgeAnswer:
        args = [cli, "-p", "--output-format", "json", "--model", model, "--tools", ""]
        args += ["--strict-mcp-config", "--setting-sources", "", "--no-session-persistence"]
        args += ["--system-prompt", system]
        env = {k: v for k, v in os.environ.items() if k not in KEY_VARS}
        with tempfile.TemporaryDirectory() as empty:  # nothing of the project in its reach
            try:
                done = subprocess.run(
                    args,
                    input=prompt,
                    cwd=empty,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_S,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise JudgeError(f"the judge did not answer: {exc}") from exc
        if done.returncode != 0:
            said = (done.stderr.strip() or done.stdout.strip())[:200]
            raise JudgeError(f"the judge exited {done.returncode}: {said}")
        return _cli_answer(done.stdout)

    return ask


class Measure(BaseModel):
    """One judged measure: its value, or why it was not measured."""

    model_config = ConfigDict(frozen=True)

    value: Any = None
    not_measured: str | None = None
    calls: list[JudgeCall] = []
    """Every call made for the measure; a call that failed keeps its error as its answer."""


class JudgeReport(BaseModel):
    """The judged measures of one head-to-head result, each with its calls."""

    model_config = ConfigDict(frozen=True)

    result: str
    """The result file judged."""
    judge: str
    measures: dict[str, Measure]


def _ask(judge: Judge, prompt: str) -> Any:
    answer = judge(system_prompt(), prompt)
    return parse_answer(answer.text if isinstance(answer, JudgeAnswer) else answer)


def _measure(judge: Judge | None, run: Callable[[Judge], Any]) -> Measure:
    """Run one measure, recording each call; a :class:`JudgeError` makes it not measured."""
    if judge is None:
        return Measure(not_measured=NO_CLI)
    calls: list[JudgeCall] = []

    def recorded(system: str, prompt: str) -> JudgeAnswer:
        sha = hashlib.sha256(f"{system}\n\n{prompt}".encode()).hexdigest()
        try:
            raw = judge(system, prompt)
        except JudgeError as exc:
            calls.append(JudgeCall(prompt_sha256=sha, answer=f"failed: {exc}"))
            raise
        answer = raw if isinstance(raw, JudgeAnswer) else JudgeAnswer(text=raw)
        calls.append(
            JudgeCall(prompt_sha256=sha, **answer.model_dump(exclude={"text"}), answer=answer.text)
        )
        return answer

    try:
        return Measure(value=run(recorded), calls=calls)
    except JudgeError as exc:  # recorded with the reason, never a made-up value
        return Measure(not_measured=f"not measured: {exc}", calls=calls)


def batch_decisions(answer: Any, start: int, size: int) -> dict[int, str]:
    """The decisions of one adjudication batch, by 0-based sample index: only papers the batch
    showed (``start + 1`` to ``start + size``), only ``include`` or ``exclude``.

    Raises:
        JudgeError: the answer has no list ``decisions``.
    """
    items = answer.get("decisions") if isinstance(answer, dict) else None
    if not isinstance(items, list):
        raise JudgeError("the judge's answer has no list 'decisions'")
    decided: dict[int, str] = {}
    for d in items:
        if not isinstance(d, dict):
            continue
        n, said = d.get("paper"), d.get("decision")
        if isinstance(n, int) and start < n <= start + size and said in ("include", "exclude"):
            decided[n - 1] = said
    return decided


def _key_file(key_dir: Path, name: str) -> Path | None:
    path = key_dir / name
    return path if path.is_file() else None


def judge_extract(result: ExtractResult, key_dir: Path, judge: Judge | None) -> dict[str, Measure]:
    """The ``extract`` measures (see the module doc).

    Raises:
        EvalError: the key's ``nuggets.yaml`` is not valid.
    """
    protocol = protocol_from_yaml(load_protocol(key_dir / "protocol.yaml")[0])
    questions = {q.id: q.text for q in protocol.extract_questions}
    items = [
        ExtractionItem(
            id=f"{j.key}:{j.question}", question=j.question, reference=j.gold, candidate=j.answer
        )
        for j in (result.extraction.judge if result.extraction else ())
        if j.answer is not None
    ]
    out: dict[str, Measure] = {}
    if not items:
        why = "no extraction table" if result.extraction is None else "no free-text answer"
        out["extraction"] = Measure(not_measured=f"not measured: {why}")
    else:
        asked = [i.id for i in items]
        out["extraction"] = _measure(
            judge,
            lambda j: extraction_counts(_ask(j, extraction_prompt(questions, items)), asked),
        )
    report = result.report
    nuggets_file, findings_file = (
        _key_file(key_dir, "nuggets.yaml"),
        _key_file(key_dir, "findings.md"),
    )
    if report is None:
        out["coverage"] = out["pairwise"] = Measure(
            not_measured="not measured: the run wrote no report"
        )
        return out
    if nuggets_file is None:
        out["coverage"] = Measure(not_measured="not measured: the key has no nuggets.yaml")
    else:
        try:
            raw = yaml.safe_load(nuggets_file.read_text(encoding="utf-8"))
            nuggets = [Nugget.model_validate(n) for n in raw["nuggets"]]
        except (OSError, yaml.YAMLError, KeyError, TypeError, ValidationError) as exc:
            raise EvalError(f"cannot read {nuggets_file}: {exc}") from exc
        out["coverage"] = _measure(
            judge, lambda j: coverage_scores(_ask(j, coverage_prompt(report, nuggets)), nuggets)
        )
    if findings_file is None:
        out["pairwise"] = Measure(not_measured="not measured: the key has no findings.md")
    else:
        published = findings_file.read_text(encoding="utf-8")

        def both_orders(j: Judge) -> list[dict[str, str]]:
            return [
                {"order": p.order, **pairwise_winners(p, _ask(j, p.prompt))}
                for p in pairwise_prompts(protocol.review_question, report, published)
            ]

        out["pairwise"] = _measure(judge, both_orders)
    return out


def adjudication_sample(rows: Sequence[Any], seed: int = SEED) -> list[Any]:
    """A seeded sample of full-text rows: up to :data:`SAMPLE` false includes, true includes and
    true excludes, and every missed include, shuffled so disagreements are not grouped."""
    rnd = random.Random(seed)
    kept = [r for r in rows if r.agent is not None]
    groups = {
        "fp": [r for r in kept if r.gold == "exclude" and r.agent in KEPT],
        "tp": [r for r in kept if r.gold == "include" and r.agent in KEPT],
        "tn": [r for r in kept if r.gold == "exclude" and r.agent not in KEPT],
    }
    sample = [r for g, n in SAMPLE.items() for r in rnd.sample(groups[g], min(n, len(groups[g])))]
    sample += [r for r in kept if r.gold == "include" and r.agent not in KEPT]
    rnd.shuffle(sample)
    return sample


def judge_screen(
    result: HeadToHeadResult, key_dir: Path, papers_dir: Path, root: Path, judge: Judge | None
) -> dict[str, Measure]:
    """The ``screen`` measure: the judge screens a sample blind from each paper's text and the
    criteria, and is scored against the review and the app afterwards.

    Raises:
        EvalError: the key or a PDF is wrong, or the run's project cannot be opened.
    """
    sample = adjudication_sample(result.full_text)
    if not sample:
        return {"adjudication": Measure(not_measured="not measured: no full-text decision")}
    key = load_key(key_dir, papers_dir)
    ids = {p.key: paper_id_for(f) for p, f in zip(key.papers, key.files, strict=True)}
    try:
        store = ProjectFlow.open(root, result.slug).store
    except Exception as exc:  # the project of the result must be there to read the papers
        raise EvalError(f"cannot open the run's project {result.slug}: {exc}") from exc
    lacking = sorted({r.key for r in sample} - ids.keys())
    if lacking:
        raise EvalError(
            f"the key {key.name} has no paper {', '.join(lacking)}: judge with the run's key"
        )
    texts = ["\n".join(p.text for p in store.read_pages(ids[r.key])) for r in sample]
    protocol = protocol_from_yaml(key.protocol)
    criteria = "\n".join(f"- {c.id}: {c.text}" for c in (*protocol.inclusion, *protocol.exclusion))

    def adjudicate(j: Judge) -> dict[str, Any]:
        decided: dict[int, str] = {}
        for start, prompt in adjudication_prompts(protocol.review_question, criteria, texts):
            size = min(BATCH, len(texts) - start)
            decided.update(batch_decisions(_ask(j, prompt), start, size))
        rows = []
        for i, r in enumerate(sample):
            app = "include" if r.agent in KEPT else "exclude"
            rows.append({"key": r.key, "review": r.gold, "app": app, "judge": decided.get(i)})
        split = [x for x in rows if x["review"] != x["app"]]
        same = [x for x in rows if x["review"] == x["app"]]
        return {
            "sampled": len(rows),
            "undecided": sum(x["judge"] is None for x in rows),
            "disagreements": len(split),
            "judge_sides_with_review": sum(x["judge"] == x["review"] for x in split),
            "judge_sides_with_app": sum(x["judge"] == x["app"] for x in split),
            "controls": len(same),
            "judge_agrees_on_controls": sum(x["judge"] == x["review"] for x in same),
            "rows": rows,
        }

    return {"adjudication": _measure(judge, adjudicate)}
