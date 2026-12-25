"""The command line (issue H0-8)."""

import json
from pathlib import Path
from typing import Any

import pytest

from literate import __version__
from literate.cli import (
    EXIT_FAILED,
    EXIT_NOT_YET,
    EXIT_OK,
    EXIT_USER_ERROR,
    NOT_YET,
    RUN_LATER,
    main,
)
from literate.core.flow import ProjectFlow
from literate.core.machine import AUTO_APPROVE_ENV, StageMachine
from literate.core.models import CostRecord, Decision, PaperRecord
from literate.core.review_config import save_config
from literate.core.store import ProjectStore
from literate.runtime.base import RuntimeConfigError
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from tests.ingest.pdfgen import make_pdf
from tests.stages.test_scoping import EXTRACT


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTO_APPROVE_ENV, raising=False)
    monkeypatch.setenv("USER", "dana")


def run(tmp_path: Path, *args: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(["--projects-dir", str(tmp_path), *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def new(tmp_path: Path, capsys: pytest.CaptureFixture[str], slug: str = "demo") -> ProjectStore:
    code, _, err = run(tmp_path, "new", slug, "--name", "Demo", "--type", "scoping", capsys=capsys)
    assert code == EXIT_OK, err
    return ProjectStore.open(tmp_path, slug)


# ---- new ----------------------------------------------------------------------------------------


def test_new_creates_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(
        tmp_path, "new", "demo", "--name", "Demo review", "--type", "rapid", capsys=capsys
    )
    assert code == EXIT_OK and err == ""
    assert "slug: demo" in out and "review_type: rapid" in out and "settings_bundle: rapid" in out
    assert "checkpoint: project" in out and "status: awaiting_review" in out
    assert "literate approve demo project" in out
    store = ProjectStore.open(tmp_path, "demo")
    assert store.meta.name == "Demo review" and store.meta.stage_status == "awaiting_review"
    kinds = [e.kind for e in store.read("events")]
    assert kinds == ["stage.start_drafting", "stage.submit"]  # no approval by the CLI itself
    assert all(e.by == "literate-cli" for e in store.read("events"))


def test_new_writes_brief(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    latest = store.read_latest("brief")
    assert latest is not None and latest[0] == 1
    assert "# Brief: Demo" in latest[1] and "## Stage log" in latest[1]
    assert (store.path / "brief" / "brief.v001.md").is_file()
    # approving appends to the brief and reports the new version
    code, out, _ = run(tmp_path, "approve", "demo", "project", "--by", "alex", capsys=capsys)
    assert code == EXIT_OK and "brief_version: 2" in out
    latest = store.read_latest("brief")
    assert latest is not None and latest[0] == 2 and "project approved by alex" in latest[1]
    # an explicit bundle, as JSON
    code, out, _ = run(
        tmp_path,
        "--json",
        "new",
        "other",
        "--name",
        "Other",
        "--type",
        "scoping",
        "--bundle",
        "systematic",
        capsys=capsys,
    )
    assert code == EXIT_OK
    data = json.loads(out)
    assert data["review_type"] == "scoping" and data["settings_bundle"] == "systematic"
    assert data["status"] == "awaiting_review" and data["path"].endswith("other")


def test_new_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, err = run(
        tmp_path, "new", "demo", "--name", "Again", "--type", "scoping", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and out == "" and "already exists" in err
    code, out, err = run(
        tmp_path, "new", "Bad Slug", "--name", "x", "--type", "scoping", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "invalid project slug" in err
    assert not (tmp_path / "Bad Slug").exists()
    code, out, err = run(
        tmp_path, "new", "blank", "--name", "  ", "--type", "scoping", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "--name must not be empty" in err
    assert not (tmp_path / "blank").exists()
    with pytest.raises(SystemExit) as exc:  # argparse rejects an unknown type
        run(tmp_path, "new", "demo2", "--name", "x", "--type", "umbrella", capsys=capsys)
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        run(
            tmp_path,
            "new",
            "demo2",
            "--name",
            "x",
            "--type",
            "scoping",
            "--bundle",
            "fast",
            capsys=capsys,
        )
    assert not (tmp_path / "demo2").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["demo"]  # nothing else was created


# ---- status -------------------------------------------------------------------------------------


def test_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    store.append(
        "decisions",
        Decision(
            paper_id="p1",
            stage="filter",
            decision="include",
            criterion="c",
            reason="r",
            confidence=0.9,
            by="agent",
        ),
    )
    store.append(
        "costs",
        CostRecord(
            runtime="fake", model="fake-1", tokens_in=1, tokens_out=1, usd=0.1234, prompt_hash="h"
        ),
    )
    code, out, err = run(tmp_path, "status", "demo", capsys=capsys)
    assert code == EXIT_OK and err == ""
    lines = out.splitlines()
    assert "checkpoint: project" in lines and "status: awaiting_review" in lines
    assert "papers: 0" in lines and "decisions: 1" in lines and "answers: 0" in lines
    assert "spent_usd: 0.1234" in lines and "send_back_notes: 0" in lines and "done: false" in lines
    # JSON keeps the raw sum (a tiny spend is not rounded to zero)
    store.append(
        "costs",
        CostRecord(
            runtime="fake", model="fake-1", tokens_in=1, tokens_out=1, usd=0.00001, prompt_hash="h"
        ),
    )
    code, out, _ = run(tmp_path, "--json", "status", "demo", capsys=capsys)
    assert json.loads(out)["spent_usd"] == pytest.approx(0.12341)


def test_status_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, _ = run(tmp_path, "--json", "status", "demo", capsys=capsys)
    assert code == EXIT_OK
    data = json.loads(out)
    assert data == {
        "slug": "demo",
        "name": "Demo",
        "review_type": "scoping",
        "settings_bundle": "scoping",
        "protocol_version": 0,
        "checkpoint": "project",
        "checkpoints": [
            "project",
            "scoping",
            "gather.upload",
            "gather.search",
            "gather.snowball",
            "filter",
            "review",
            "synthesis",
            "done",
        ],
        "status": "awaiting_review",
        "done": False,
        "papers": 0,
        "decisions": 0,
        "answers": 0,
        "spent_usd": 0.0,
        "model_changes": [],
        "send_back_notes": [],
        "failure_reason": None,
        "search": True,  # the tests switch searching on (tests/conftest.py)
        "failed_merges": [],
    }


def test_status_says_when_the_model_behind_a_name_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from literate.core.models import CostRecord

    store = new(tmp_path, capsys)
    _, out, _ = run(tmp_path, "status", "demo", capsys=capsys)
    assert "model_changes: none" in out
    for model in ("gpt-4o-mini-2024-07-18", "gpt-4o-mini-2026-01-01"):
        store.append(
            "costs",
            CostRecord(
                runtime="openai",
                model=model,
                requested_model="gpt-4o-mini",
                tokens_in=1,
                tokens_out=1,
                usd=0.0,
                stage="filter",
                prompt_hash="h",
            ),
        )
    _, out, _ = run(tmp_path, "status", "demo", capsys=capsys)
    assert "model_changes: The model behind `gpt-4o-mini` (openai) changed from" in out
    _, out, _ = run(tmp_path, "--json", "status", "demo", capsys=capsys)
    [change] = json.loads(out)["model_changes"]
    assert (change["before"], change["after"]) == (
        "gpt-4o-mini-2024-07-18",
        "gpt-4o-mini-2026-01-01",
    )
    assert change["stage"] == "filter" and change["message"].startswith("The model behind")


# ---- approve and send-back ----------------------------------------------------------------------


def test_approve(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, err = run(tmp_path, "approve", "demo", "project", "--by", "alex", capsys=capsys)
    assert code == EXIT_OK and err == ""
    assert (
        "approved: project" in out and "checkpoint: scoping" in out and "status: not_started" in out
    )
    store = ProjectStore.open(tmp_path, "demo")
    assert store.meta.current_stage == "scoping"
    approval = [e for e in store.read("events") if e.kind == "stage.approve"]
    assert len(approval) == 1 and approval[0].by == "alex"
    # JSON form
    code, out, _ = run(tmp_path, "--json", "status", "demo", capsys=capsys)
    assert json.loads(out)["checkpoint"] == "scoping"


def test_approve_default_by(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    new(tmp_path, capsys)
    code, _, _ = run(tmp_path, "approve", "demo", "project", capsys=capsys)
    assert code == EXIT_OK
    store = ProjectStore.open(tmp_path, "demo")
    assert [e.by for e in store.read("events") if e.kind == "stage.approve"] == ["dana"]
    # --by is stripped, so padding cannot smuggle a reserved id past the machine
    new(tmp_path, capsys, slug="padded")
    code, _, err = run(tmp_path, "approve", "padded", "project", "--by", " agent ", capsys=capsys)
    assert code == EXIT_USER_ERROR and "agent" in err
    code, _, _ = run(tmp_path, "approve", "padded", "project", "--by", " kim ", capsys=capsys)
    assert code == EXIT_OK
    padded = ProjectStore.open(tmp_path, "padded")
    assert [e.by for e in padded.read("events") if e.kind == "stage.approve"] == ["kim"]
    # with no --by and no $USER, approving is refused
    new(tmp_path, capsys, slug="two")
    monkeypatch.delenv("USER")
    code, out, err = run(tmp_path, "approve", "two", "project", capsys=capsys)
    assert code == EXIT_USER_ERROR and out == "" and "--by is required" in err
    assert ProjectStore.open(tmp_path, "two").meta.current_stage == "project"


def test_approve_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    new(tmp_path, capsys)
    # wrong checkpoint
    code, out, err = run(tmp_path, "approve", "demo", "scoping", "--by", "alex", capsys=capsys)
    assert code == EXIT_USER_ERROR and out == "" and "current checkpoint is 'project'" in err
    code, _, err = run(tmp_path, "approve", "demo", "nonsense", "--by", "alex", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown checkpoint 'nonsense'" in err
    code, _, err = run(tmp_path, "approve", "demo", "done", "--by", "alex", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown checkpoint 'done'" in err
    # forbidden approvers: design rule 1 lives in the machine, the CLI just reports it
    for by in ("agent", "system", "auto"):
        code, out, err = run(tmp_path, "approve", "demo", "project", "--by", by, capsys=capsys)
        assert code == EXIT_USER_ERROR and out == "", by
    code, _, err = run(tmp_path, "approve", "demo", "project", "--by", "  ", capsys=capsys)
    assert code == EXIT_USER_ERROR and "--by is required" in err
    assert ProjectStore.open(tmp_path, "demo").meta.current_stage == "project"
    # auto is allowed only in the eval's unattended mode
    monkeypatch.setenv(AUTO_APPROVE_ENV, "1")
    code, out, _ = run(tmp_path, "approve", "demo", "project", "--by", "auto", capsys=capsys)
    assert code == EXIT_OK and "checkpoint: scoping" in out
    # a status that cannot be approved
    code, _, err = run(tmp_path, "approve", "demo", "scoping", "--by", "alex", capsys=capsys)
    assert code == EXIT_USER_ERROR and "not_started" in err


def test_send_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, err = run(
        tmp_path,
        "send-back",
        "demo",
        "project",
        "--note",
        "use rapid",
        "--by",
        "alex",
        capsys=capsys,
    )
    assert code == EXIT_OK and err == ""
    assert "sent_back: project" in out and "status: sent_back" in out and "note: use rapid" in out
    store = ProjectStore.open(tmp_path, "demo")
    assert store.meta.stage_status == "sent_back"
    code, out, err = run(tmp_path, "status", "demo", capsys=capsys)
    assert "send_back_notes: 1" in out
    # an empty note, a forbidden actor, and the wrong status are refused
    code, _, err = run(
        tmp_path, "send-back", "demo", "project", "--note", "  ", "--by", "alex", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "--note must say" in err
    code, _, err = run(
        tmp_path, "send-back", "demo", "project", "--note", "x", "--by", "agent", capsys=capsys
    )
    assert code == EXIT_USER_ERROR
    code, _, err = run(
        tmp_path, "send-back", "demo", "project", "--note", "x", "--by", "alex", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "sent_back" in err


# ---- show ---------------------------------------------------------------------------------------


def test_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    code, out, err = run(tmp_path, "show", "demo", "project", capsys=capsys)
    assert code == EXIT_OK and err == ""
    assert "name: Demo" in out and "review_type: scoping" in out and "  reviewers: 1" in out
    assert (
        "  human_checks: unsure_and_includes" in out and "  reporting_checklist: PRISMA-ScR" in out
    )
    assert "  required_fields: title, year, source" in out and "  quality_scoring: false" in out
    code, out, _ = run(tmp_path, "--json", "show", "demo", "project", capsys=capsys)
    data = json.loads(out)
    assert data["name"] == "Demo"  # the project's name, not the bundle's
    assert data["settings"]["name"] == "scoping" and data["settings"]["reviewers"] == 1
    assert data["settings"]["required_fields"] == ["title", "year", "source"]
    # scoping shows the protocol; none yet
    code, out, _ = run(tmp_path, "show", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK and "nothing to show: the project has no protocol yet" in out
    store.write_version("protocol", "questions:\n  - q1")
    store.write_version("protocol", "questions:\n  - q1\n  - q2")
    code, out, _ = run(tmp_path, "show", "demo", "scoping", capsys=capsys)
    assert "document: protocol" in out and "version: 2" in out and "- q2" in out
    # synthesis shows the latest report
    code, out, _ = run(tmp_path, "show", "demo", "synthesis", capsys=capsys)
    assert code == EXIT_OK and "nothing to show: no report yet" in out
    store.write_version("report", "# Report\nfindings")
    code, out, _ = run(tmp_path, "--json", "show", "demo", "synthesis", capsys=capsys)
    data = json.loads(out)
    assert data["document"] == "report" and data["version"] == 1 and "findings" in data["text"]
    code, _, err = run(tmp_path, "show", "demo", "done", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown checkpoint" in err
    code, _, err = run(tmp_path, "show", "demo", "nope", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown checkpoint" in err


# ---- the rest -----------------------------------------------------------------------------------


def test_not_yet_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name, item in NOT_YET.items():
        code, out, err = run(tmp_path, name, "demo", "scoping", "--whatever", capsys=capsys)
        assert code == EXIT_NOT_YET and out == "", name
        assert "not implemented yet" in err and item.split(" ")[0] in err, name
    assert set(NOT_YET) == set()


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0 and __version__ in capsys.readouterr().out
    assert main([]) == EXIT_USER_ERROR
    err = capsys.readouterr().err
    for command in (
        "new",
        "status",
        "approve",
        "send-back",
        "show",
        "run",
        "chat",
        "export",
        "eval",
    ):
        assert command in err
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0


def test_unknown_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for args in (
        ["status", "ghost"],
        ["approve", "ghost", "project", "--by", "a"],
        ["show", "ghost", "project"],
    ):
        code, out, err = run(tmp_path, *args, capsys=capsys)
        assert code == EXIT_USER_ERROR and out == "" and "no project 'ghost'" in err, args
    assert not any(tmp_path.iterdir())  # nothing was written
    # the projects dir defaults to the environment variable
    monkeypatch.setenv("LITERATE_PROJECTS_DIR", str(tmp_path))
    assert main(["new", "envproj", "--name", "E", "--type", "scoping"]) == EXIT_OK
    assert (tmp_path / "envproj" / "project.yaml").is_file()
    capsys.readouterr()


# ---- run scoping and edit (H1-2c) ------------------------------------------------------------

SCOPING_OUTPUT: dict[str, Any] = {
    "review_question": "How are LLMs evaluated on long documents?",
    "research_questions": ["Which benchmarks are used?"],
    "questions": [
        {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
        {"text": "Is it released?", "answer_type": "yes_no", **EXTRACT},
    ],
    "inclusion": ["Evaluates an LLM"],
    "exclusion": ["Written in a language other than English"],
    "recommendation": {"review_type": "scoping", "reason": "Mapping question."},
    "clarifying_questions": ["Any date limit?"],
}


def _fake(monkeypatch: pytest.MonkeyPatch, *turns: FakeTurn) -> list[str]:
    """Make the CLI build a fake runtime playing ``turns``; returns the runtime names asked for."""
    asked: list[str] = []

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        asked.append(name)
        if name not in ("openai", "fake"):
            raise ValueError(f"unknown runtime {name!r}")
        return FakeRuntime(list(turns), tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    return asked


def _at_scoping(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> ProjectStore:
    new(tmp_path, capsys)
    assert run(tmp_path, "approve", "demo", "project", capsys=capsys)[0] == EXIT_OK
    return ProjectStore.open(tmp_path, "demo")


def test_run_scoping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    asked = _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    code, out, err = run(tmp_path, "--json", "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["ok"] is True and data["status"] == "awaiting_review"
    assert data["protocol_version"] == 1 and data["stop_reason"] == "completed"
    assert asked == ["fake"]  # LITERATE_RUNTIME picked it
    store = ProjectStore.open(tmp_path, "demo")
    assert store.list_versions("protocol") == [1]
    assert [m.text for m in store.read("chat")] == ["Any date limit?"]


def test_run_follows_the_review_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _at_scoping(tmp_path, capsys)
    asked = _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    save_config(store, {"runtime": "openai"}, by="dana")
    code, _, err = run(tmp_path, "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK, err
    assert asked == ["openai"]  # the review's config, over LITERATE_RUNTIME
    store.write_config_text("runtime: [broken]\n")
    code, _, err = run(tmp_path, "chat", "demo", "hello", capsys=capsys)
    assert code != EXIT_OK and "config.yaml cannot be read" in err


def test_run_on_a_local_llm_passes_its_model_and_address(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _at_scoping(tmp_path, capsys)
    built: list[tuple[str, dict[str, Any]]] = []

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        built.append((name, options))
        return FakeRuntime([FakeTurn.final(SCOPING_OUTPUT)], tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    save_config(
        store,
        {"runtime": "local", "model": "qwen2.5:7b", "base_url": "http://box:11434/v1"},
        by="dana",
    )
    code, _, err = run(tmp_path, "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK, err
    assert built == [("local", {"model": "qwen2.5:7b", "base_url": "http://box:11434/v1"})]


def test_run_uses_the_review_budget(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _at_scoping(tmp_path, capsys)
    budgets: list[float] = []

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        budgets.append(tracker.budget_usd)
        return FakeRuntime([FakeTurn.final(SCOPING_OUTPUT)], tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)
    monkeypatch.setenv("LITERATE_RUNTIME", "fake")
    monkeypatch.setenv("LITERATE_BUDGET_USD", "25")
    save_config(store, {"budget_usd": 3}, by="dana")
    code, _, err = run(tmp_path, "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK, err
    assert budgets == [3.0]


def test_run_scoping_with_questions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    mine = tmp_path / "mine.txt"
    mine.write_text("- Who funded the work?\n")
    code, out, err = run(
        tmp_path,
        "run",
        "demo",
        "scoping",
        "--questions",
        str(mine),
        "--request",
        "keep it short",
        "--runtime",
        "openai",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    assert "protocol_version: 1" in out and "cost_usd: 0.0000" in out
    store = ProjectStore.open(tmp_path, "demo")
    assert store.list_files() == ["mine.txt"]
    latest = store.read_latest("protocol")
    assert latest is not None and "Who funded the work?" in latest[1]


def test_run_scoping_bad_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _at_scoping(tmp_path, capsys)
    asked = _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    events = len(store.read("events"))
    empty = tmp_path / "empty.txt"
    empty.write_text("\n")
    good = tmp_path / "good.txt"
    good.write_text("A question?\n")
    for args, message in (
        (["--questions", str(tmp_path / "missing.txt")], "cannot read"),
        (["--questions", str(good), "--questions", str(empty)], "no questions"),
        (["--runtime", "nope"], "unknown runtime"),
    ):
        code, out, err = run(tmp_path, "run", "demo", "scoping", *args, capsys=capsys)
        assert code == EXIT_USER_ERROR and message in err and out == "", args
    store = ProjectStore.open(tmp_path, "demo")
    assert store.list_files() == [] and len(store.read("events")) == events
    assert asked == ["nope"]  # the bad lists were refused before a runtime was built
    monkeypatch.setenv("LITERATE_RUNTIME", "nope")
    code, _, err = run(tmp_path, "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_USER_ERROR and "LITERATE_RUNTIME" in err


def test_run_scoping_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    _fake(monkeypatch, FakeTurn.failure("HTTP 500"))
    code, out, err = run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_FAILED
    assert "status: failed" in out and "reason: error: HTTP 500" in out
    assert "scoping failed: error: HTTP 500" in err
    assert ProjectStore.open(tmp_path, "demo").meta.stage_status == "failed"
    # a failed checkpoint can be run again
    _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    code, out, err = run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK and "status: awaiting_review" in out, err


def test_run_wrong_checkpoint_or_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    new(tmp_path, capsys)
    _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT), FakeTurn.final(SCOPING_OUTPUT))
    code, _, err = run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_USER_ERROR and "at project" in err  # project not approved yet
    for checkpoint, item in RUN_LATER.items():
        code, out, err = run(tmp_path, "run", "demo", checkpoint, capsys=capsys)
        assert code == EXIT_NOT_YET and out == "" and item.split(" ")[0] in err, checkpoint
    code, _, err = run(tmp_path, "run", "demo", "project", capsys=capsys)
    assert code == EXIT_NOT_YET and "a person completes" in err
    run(tmp_path, "approve", "demo", "project", capsys=capsys)
    assert run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)[0] == 0
    code, _, err = run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_USER_ERROR and "awaiting_review" in err


def test_edit_scoping(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    edited = tmp_path / "edited.yaml"
    edited.write_text("review_question: Mine\nquestions:\n- {id: Q1, text: Only this}\n")
    # before a draft the person may write it (H1-12a): shown on a second project
    new(tmp_path, capsys, slug="own")
    assert run(tmp_path, "approve", "own", "project", capsys=capsys)[0] == EXIT_OK
    code, out, err = run(tmp_path, "edit", "own", "scoping", str(edited), capsys=capsys)
    assert code == EXIT_OK, err
    assert "protocol_version: 1" in out and "status: awaiting_review" in out
    _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    assert run(tmp_path, "run", "demo", "scoping", "--runtime", "fake", capsys=capsys)[0] == 0
    store = ProjectStore.open(tmp_path, "demo")
    events = len(store.read("events"))
    bad = tmp_path / "bad.yaml"
    bad.write_text("review_question: x\nquestions: []\n")
    for args, message in (
        ([str(bad)], "invalid protocol"),
        ([str(tmp_path / "missing.yaml")], "cannot read"),
        ([str(edited), "--by", "agent"], "human id"),
    ):
        code, _, err = run(tmp_path, "edit", "demo", "scoping", *args, capsys=capsys)
        assert code == EXIT_USER_ERROR and message in err, args
    code, _, err = run(tmp_path, "edit", "demo", "filter", str(edited), capsys=capsys)
    assert code == EXIT_USER_ERROR and "only the scoping protocol" in err
    store = ProjectStore.open(tmp_path, "demo")
    assert store.list_versions("protocol") == [1] and len(store.read("events")) == events
    # a person's edit becomes version 2 and is what approval adopts
    code, out, err = run(tmp_path, "edit", "demo", "scoping", str(edited), capsys=capsys)
    assert code == EXIT_OK, err
    assert "protocol_version: 2" in out and "status: awaiting_review" in out
    store = ProjectStore.open(tmp_path, "demo")
    edit_event = store.read("events")[-1]
    assert edit_event.kind == "protocol.edited" and edit_event.by == "dana"
    assert edit_event.data == {"version": 2, "written": False}
    assert run(tmp_path, "approve", "demo", "scoping", capsys=capsys)[0] == EXIT_OK
    store = ProjectStore.open(tmp_path, "demo")
    assert store.meta.protocol_version == 2
    latest = store.read_latest("brief")
    assert latest is not None and "Mine (protocol v2)" in latest[1]


def test_run_scoping_list_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _at_scoping(tmp_path, capsys)
    _fake(monkeypatch, FakeTurn.final(SCOPING_OUTPUT))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "q.txt").write_text("First list?\n")
    (tmp_path / "b" / "q.txt").write_text("Second list?\n")
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "Q.txt").write_text("Third list?\n")
    (tmp_path / "c" / "Taken.txt").write_text("Someone else's file?\n")
    (tmp_path / "ok.txt").write_text("Fine?\n")
    (tmp_path / "_notes.txt").write_text("Bad name?\n")
    store.add_file("taken.txt", b"Someone else's file?\n")
    (tmp_path / "taken.txt").write_text("Mine?\n")
    for paths, message in (
        ([tmp_path / "a" / "q.txt", tmp_path / "b" / "q.txt"], "two question lists are named"),
        ([tmp_path / "ok.txt", tmp_path / "_notes.txt"], "_notes.txt"),
        ([tmp_path / "taken.txt"], "already holds a different file"),
        ([tmp_path / "a" / "q.txt", tmp_path / "c" / "Q.txt"], "(ignoring case)"),
        ([tmp_path / "c" / "Taken.txt"], "files/taken.txt differs from 'Taken.txt' only in case"),
    ):
        args = [arg for p in paths for arg in ("--questions", str(p))]
        code, _, err = run(
            tmp_path, "run", "demo", "scoping", "--runtime", "fake", *args, capsys=capsys
        )
        assert code == EXIT_USER_ERROR and message in err, paths
        assert ProjectStore.open(tmp_path, "demo").list_files() == ["taken.txt"], paths
    # the same content under the same name is reused, not refused
    store.add_file("same.txt", b"Same?\n")
    (tmp_path / "same.txt").write_text("Same?\n")
    code, out, err = run(
        tmp_path,
        "run",
        "demo",
        "scoping",
        "--runtime",
        "fake",
        "--questions",
        str(tmp_path / "same.txt"),
        capsys=capsys,
    )
    assert code == EXIT_OK, err


def test_runtime_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)

    def no_key(name: str, tracker: CostTracker, **options: Any) -> Any:
        raise RuntimeConfigError("OPENAI_API_KEY is not set")

    monkeypatch.setattr("literate.cli.make_runtime", no_key)
    code, _, err = run(tmp_path, "run", "demo", "scoping", capsys=capsys)
    assert code == EXIT_USER_ERROR and "cannot start the openai runtime" in err

    def bug(name: str, tracker: CostTracker, **options: Any) -> Any:
        raise TypeError("unexpected keyword")

    monkeypatch.setattr("literate.cli.make_runtime", bug)
    with pytest.raises(TypeError):  # a programming error is not dressed up as a user error
        main(["--projects-dir", str(tmp_path), "run", "demo", "scoping"])


# ---- chat (H1-3) ---------------------------------------------------------------------------------


def test_chat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    code, out, _ = run(tmp_path, "chat", "demo", capsys=capsys)
    assert code == EXIT_OK and "no chat messages yet" in out
    action = {"kind": "run", "checkpoint": "scoping", "request": "add cost"}
    _fake(monkeypatch, FakeTurn.final({"reply": "Scoping is next."}))
    code, out, err = run(
        tmp_path, "chat", "demo", "where are we?", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert out.startswith("ok: true") and "Scoping is next." in out
    assert "proposed" not in out
    _fake(monkeypatch, FakeTurn.final({"reply": "I can redraft it.", "action": action}))
    code, out, err = run(
        tmp_path, "--json", "chat", "demo", "redo it with cost", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["reply"] == "I can redraft it."
    assert data["proposed"]["command"] == "literate run demo scoping --request='add cost'"
    store = ProjectStore.open(tmp_path, "demo")
    assert store.meta.stage_status == "not_started"  # the chat never acts
    code, out, _ = run(tmp_path, "--json", "chat", "demo", capsys=capsys)
    messages = json.loads(out)["messages"]
    assert [m["role"] for m in messages] == ["user", "agent", "user", "agent"]
    code, out, _ = run(tmp_path, "chat", "demo", capsys=capsys)
    assert "[user] where are we?" in out and "[agent] I can redraft it." in out


def test_chat_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_scoping(tmp_path, capsys)
    _fake(monkeypatch, FakeTurn.failure("HTTP 500"))
    code, out, err = run(tmp_path, "chat", "demo", "hi", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_FAILED and "reason: error: HTTP 500" in out
    assert "the chat agent failed" in err
    code, _, err = run(tmp_path, "chat", "demo", "  ", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_USER_ERROR and "blank" in err
    code, _, err = run(tmp_path, "chat", "demo", "hi", "--runtime", "nope", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown runtime" in err
    code, _, err = run(tmp_path, "chat", "ghost", "hi", capsys=capsys)
    assert code == EXIT_USER_ERROR and "ghost" in err
    ProjectStore.create(tmp_path, "bare", "Bare", "scoping")  # made without a brief
    code, _, err = run(tmp_path, "chat", "bare", "hi", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no brief" in err


# ---- upload (H2-1b) ------------------------------------------------------------------------------


def test_upload(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, _ = run(tmp_path, "show", "demo", "gather.upload", capsys=capsys)
    assert code == EXIT_OK and "no papers in the library yet" in out
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(make_pdf([["A Study Of Long Documents", "Abstract", "Text."]]))
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    code, out, err = run(tmp_path, "upload", "demo", str(pdf), capsys=capsys)
    assert code == EXIT_OK, err
    assert "added      paper.pdf -> p-" in out and "library_size: 1" in out
    assert "checkpoint: project" in out  # before gather.upload: no transition
    code, out, err = run(tmp_path, "upload", "demo", str(pdf), str(bad), capsys=capsys)
    assert code == EXIT_FAILED and "1 of 2 files failed" in err
    assert "duplicate  paper.pdf" in out and "failed     bad.pdf: PdfReadError" in out
    code, out, _ = run(tmp_path, "--json", "show", "demo", "gather.upload", capsys=capsys)
    (paper,) = json.loads(out)["papers"]
    assert paper["title"] == "A Study Of Long Documents" and paper["pages"] == 1
    code, out, _ = run(tmp_path, "show", "demo", "gather.upload", capsys=capsys)
    assert "1 pp  A Study Of Long Documents" in out


def test_upload_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, _, err = run(tmp_path, "upload", "demo", str(tmp_path / "missing.pdf"), capsys=capsys)
    assert code == EXIT_USER_ERROR and "cannot read" in err
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(make_pdf([["A Study Of Long Documents"]]))
    code, _, err = run(tmp_path, "upload", "demo", str(pdf), "--by", "agent", capsys=capsys)
    assert code == EXIT_USER_ERROR and "human id" in err
    assert ProjectStore.open(tmp_path, "demo").list_files() == []


def test_upload_while_awaiting_review(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    flow.approve("project", by="dana")
    store.write_version("protocol", "review_question: Why\nquestions:\n- {id: Q1, text: How}\n")
    flow.start_drafting("scoping")
    flow.submit("scoping")
    flow.approve("scoping", by="dana")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(make_pdf([["A Study Of Long Documents"]]))
    assert run(tmp_path, "upload", "demo", str(pdf), capsys=capsys)[0] == EXIT_OK
    more = tmp_path / "more.pdf"
    more.write_bytes(make_pdf([["Another Study Of Reasoning"]]))
    code, out, err = run(tmp_path, "upload", "demo", str(more), capsys=capsys)
    assert code == EXIT_OK, err
    assert "library_size: 2" in out and "status: awaiting_review" in out


def test_submit_the_library_as_it_is(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(make_pdf([["A Study Of Long Documents"]]))
    assert run(tmp_path, "upload", "demo", str(pdf), capsys=capsys)[0] == EXIT_OK
    flow = ProjectFlow(store)
    flow.approve("project", by="dana")
    store.write_version("protocol", "review_question: Why\nquestions:\n- {id: Q1, text: How}\n")
    flow.start_drafting("scoping")
    flow.submit("scoping")
    flow.approve("scoping", by="dana")
    code, out, err = run(tmp_path, "submit", "demo", "gather.upload", capsys=capsys)
    assert code == EXIT_OK, err
    assert "status: awaiting_review" in out and "summary: 1 paper in the library" in out
    code, _, err = run(tmp_path, "submit", "demo", "gather.upload", capsys=capsys)
    assert code == EXIT_USER_ERROR and "already awaits review" in err


def test_reporting_records_that_the_review_is_not_registered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#747: the statement can be given from the CLI, and it keeps the other details."""
    store = new(tmp_path, capsys)
    store.update_meta(funding="NIST")
    code, out, err = run(tmp_path, "reporting", "demo", capsys=capsys)
    assert code == EXIT_OK, err
    assert "not_registered: false" in out and "funding: NIST" in out
    code, _, err = run(
        tmp_path, "reporting", "demo", "--not-registered", "--by", "agent", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "human" in err
    code, out, err = run(
        tmp_path, "reporting", "demo", "--not-registered", "--by", "dana", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert "not_registered: true" in out and "funding: NIST" in out
    meta = ProjectStore.open(tmp_path, "demo").meta
    assert meta.not_registered is True and meta.funding == "NIST" and meta.registration is None


def test_go_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    flow.approve("project", by="dana")
    code, _, err = run(tmp_path, "go-back", "demo", "scoping", "--by", "dana", capsys=capsys)
    assert code == EXIT_USER_ERROR and "not before the current checkpoint" in err
    code, out, err = run(
        tmp_path,
        "go-back",
        "demo",
        "project",
        "--note",
        "change the LLM",
        "--by",
        "dana",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    assert "checkpoint: project" in out and "status: awaiting_review" in out
    assert StageMachine(store).history()[-1].data["note"] == "change the LLM"


# ---- gather.search (H2-4c) -----------------------------------------------------------------------


def _at_gather_search(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> ProjectStore:
    from tests.stages.test_search import Provider, _to_gather_search

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_gather_search(flow, [])
    monkeypatch.setattr("literate.core.review_config.connector_for", lambda name: Provider()(name))
    return flow.store


def test_gather_search_from_plan_to_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import _output

    _at_gather_search(tmp_path, capsys, monkeypatch)
    _fake(monkeypatch, FakeTurn.final(_output()))
    code, out, err = run(
        tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert "plan_version: 1" in out and "approve-queries" in out
    code, out, _ = run(tmp_path, "show", "demo", "gather.search", capsys=capsys)
    assert "document: query_plan" in out and "queries: not approved" in out
    assert "total: 287135" in out
    # the checkpoint cannot be approved on the plan alone
    code, _, err = run(tmp_path, "approve", "demo", "gather.search", capsys=capsys)
    assert code == EXIT_USER_ERROR and "approve the queries first" in err
    code, out, err = run(tmp_path, "approve-queries", "demo", capsys=capsys)
    assert code == EXIT_OK, err
    assert "approved_plan: 1" in out and "status: drafting" in out
    code, out, err = run(tmp_path, "--json", "run", "demo", "gather.search", capsys=capsys)
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["status"] == "awaiting_review" and data["plan_version"] == 1
    assert [(r["database"], r["status"], r["total"]) for r in data["runs"]] == [
        ("openalex", "ok", 287135),
        ("arxiv", "ok", 982),
    ]
    code, out, _ = run(tmp_path, "--json", "show", "demo", "gather.search", capsys=capsys)
    shown = json.loads(out)
    assert shown["queries_approved_by"] == "dana" and len(shown["runs"]) == 2
    code, out, err = run(tmp_path, "approve", "demo", "gather.search", capsys=capsys)
    assert code == EXIT_OK, err
    assert "checkpoint: gather.snowball" in out
    code, out, _ = run(tmp_path, "show", "demo", "gather.search", capsys=capsys)
    assert (
        "identified: 6 from databases, 0 uploaded; 0 duplicates removed; 6 after duplicates removed"
        in out
    )


def test_gather_search_cli_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import _output

    _at_gather_search(tmp_path, capsys, monkeypatch)
    code, _, err = run(tmp_path, "approve-queries", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "awaits review" in err
    code, out, _ = run(tmp_path, "show", "demo", "gather.search", capsys=capsys)
    assert code == EXIT_OK and "no query plan yet" in out
    code, _, err = run(
        tmp_path, "run", "demo", "gather.search", "--questions", "q.txt", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "scoping only" in err
    _fake(monkeypatch, FakeTurn.final({"concepts": []}))
    code, out, err = run(
        tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_FAILED and "invalid_output" in err and "ok: false" in out
    _fake(monkeypatch, FakeTurn.final(_output()))
    assert run(tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys)[0] == 0
    code, _, err = run(tmp_path, "approve-queries", "demo", "--by", "agent", capsys=capsys)
    assert code == EXIT_USER_ERROR and "human id" in err
    code, _, err = run(tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_USER_ERROR and "awaiting_review" in err


def test_gather_search_after_a_send_back_runs_the_agent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_search import _output

    _at_gather_search(tmp_path, capsys, monkeypatch)
    _fake(monkeypatch, FakeTurn.final(_output()), FakeTurn.final(_output()))
    assert run(tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys)[0] == 0
    assert run(tmp_path, "approve-queries", "demo", capsys=capsys)[0] == 0
    code, _, err = run(tmp_path, "run", "demo", "gather.search", "--request", "x", capsys=capsys)
    assert code == EXIT_USER_ERROR and "without a model" in err  # agent flags refused here
    assert run(tmp_path, "run", "demo", "gather.search", capsys=capsys)[0] == 0
    run(tmp_path, "send-back", "demo", "gather.search", "--note", "add PubMed", capsys=capsys)
    ProjectFlow.open(tmp_path, "demo").start_drafting("gather.search")  # an agent run that died
    _fake(monkeypatch, FakeTurn.final(_output()))
    code, out, err = run(
        tmp_path, "run", "demo", "gather.search", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert "plan_version: 2" in out  # the agent drafted a new plan; v1 results were not resent


# ---- gather.snowball (H2-6c) ---------------------------------------------------------------------


def _at_gather_snowball(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    from tests.stages.test_snowball import _to_snowball, provider

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_snowball(flow)
    monkeypatch.setattr("literate.core.review_config.connector_for", provider)
    return flow.store


def test_gather_snowball_run_show_approve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_snowball import GO, _selection

    store = _at_gather_snowball(tmp_path, monkeypatch)
    code, out, _ = run(tmp_path, "show", "demo", "gather.snowball", capsys=capsys)
    assert code == EXIT_OK and "no snowball draft yet" in out
    _fake(monkeypatch, FakeTurn.final(_selection(GO)))
    code, out, err = run(
        tmp_path, "--json", "run", "demo", "gather.snowball", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["status"] == "awaiting_review" and data["draft_version"] == 1
    assert data["candidates"] == 12 and data["selected"] == 1 and data["cost_usd"] == 0.0
    code, out, _ = run(tmp_path, "show", "demo", "gather.snowball", capsys=capsys)
    assert "document: snowball" in out and "version: 1" in out and f"id: {GO}" in out
    assert "added by citation searching" not in out
    code, _, err = run(tmp_path, "run", "demo", "gather.snowball", capsys=capsys)
    assert code == EXIT_USER_ERROR and "awaiting_review" in err
    code, out, err = run(tmp_path, "approve", "demo", "gather.snowball", capsys=capsys)
    assert code == EXIT_OK, err
    assert "checkpoint: filter" in out
    assert store.read_paper(GO).found_via == "snowball"
    code, out, _ = run(tmp_path, "show", "demo", "gather.snowball", capsys=capsys)
    assert "added by citation searching: 1" in out


def test_gather_snowball_cli_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _at_gather_snowball(tmp_path, monkeypatch)
    code, _, err = run(
        tmp_path, "run", "demo", "gather.snowball", "--questions", "q.txt", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "scoping only" in err
    code, _, err = run(
        tmp_path, "run", "demo", "gather.snowball", "--runtime", "nope", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "nope" in err
    _fake(monkeypatch, FakeTurn.final({"selected": [{"id": "openalex-W0", "reason": "x"}]}))
    code, out, err = run(
        tmp_path, "run", "demo", "gather.snowball", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_FAILED and "invalid_output" in err
    assert "ok: false" in out and "status: failed" in out
    asked = _fake(monkeypatch, FakeTurn.final({"selected": []}))
    code, out, err = run(
        tmp_path, "run", "demo", "gather.snowball", "--request", "only 2024", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert asked == ["openai"] and "selected: 0" in out


# ---- filter (H3-1b) ------------------------------------------------------------------------------


def _at_filter(tmp_path: Path) -> ProjectStore:
    from tests.stages.test_filter import _to_filter

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_filter(flow, start=False)
    return flow.store


def _queue(monkeypatch: pytest.MonkeyPatch, *turns: FakeTurn) -> None:
    """Make the CLI's fake runtime play ``turns`` in order across all its runs."""
    queue = list(turns)

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        return FakeRuntime(lambda messages: queue.pop(0) if queue else None, tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)


def _per_paper(monkeypatch: pytest.MonkeyPatch, turns: dict[str, list[FakeTurn]]) -> None:
    """Make the CLI's fake runtime answer each paper with its own turns, in order."""

    def factory(name: str, tracker: CostTracker, **options: Any) -> FakeRuntime:
        def script(messages: list[Any]) -> FakeTurn | None:
            first = messages[0].content
            paper = next(p for p in turns if f"Paper id: {p}\n" in first)
            return turns[paper].pop(0) if turns[paper] else None

        return FakeRuntime(script, tracker)

    monkeypatch.setattr("literate.cli.make_runtime", factory)


def _label_all(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    labels = tmp_path / "labels.yaml"
    labels.write_text(
        "labels:\n"
        "  - {paper: p-abs, decision: exclude, criterion: E1, reason: not English}\n"
        "  - {paper: p-text, decision: unsure, criterion: I1, reason: cannot tell}\n"
    )
    assert run(tmp_path, "decide", "demo", "--file", str(labels), capsys=capsys)[0] == EXIT_OK


def test_filter_run_and_show(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_filter import _output

    _at_filter(tmp_path)
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK and "no decisions yet" in out and "unscreened: p-abs, p-text" in out
    _label_all(tmp_path, capsys)
    _per_paper(
        monkeypatch,
        {
            "p-abs": [FakeTurn.final(_output(e1="met"))],
            "p-text": [FakeTurn.final(_output(i1="unclear"))],
        },
    )
    code, out, err = run(
        tmp_path, "--json", "run", "demo", "filter", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["status"] == "awaiting_review" and data["screened"] == 2
    assert data["counts"] == {"include": 0, "exclude": 1, "unsure": 1}
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    lines = [line for line in out.splitlines() if line.startswith(("unsure", "exclude"))]
    assert lines[0].startswith("unsure   p-text  I1  0.90")  # unsure first
    assert lines[1].startswith("exclude  p-abs  E1  0.90")
    assert "unscreened" not in out
    assert "calibration: 2 of 2 labelled, 2 compared, agreement 1.00, kappa 1.00" in out
    assert "checks due: none" in out
    code, out, _ = run(tmp_path, "--json", "show", "demo", "filter", capsys=capsys)
    shown = json.loads(out)
    assert [d["paper_id"] for d in shown["decisions"]] == ["p-text", "p-abs"]
    check = shown["decisions"][1]["checks"][1]
    assert check == {"id": "E1", "verdict": "met", "reason": "Written in English."}
    assert shown["checks_due"] == []
    code, out, err = run(tmp_path, "approve", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK, err
    assert "checkpoint: review" in out


def test_filter_run_failure_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_filter import _output

    _at_filter(tmp_path)
    _label_all(tmp_path, capsys)
    _per_paper(
        monkeypatch,
        {
            "p-abs": [FakeTurn.failure("HTTP 500"), FakeTurn.failure("HTTP 500")],
            "p-text": [FakeTurn.final(_output())],
        },
    )
    code, out, err = run(tmp_path, "run", "demo", "filter", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_FAILED and "unscreened: 1 of 2 papers" in err
    assert "status: failed" in out and "screened: 1" in out
    code, _, err = run(tmp_path, "run", "demo", "filter", "--questions", "q.txt", capsys=capsys)
    assert code == EXIT_USER_ERROR and "scoping only" in err


# ---- decide (H3-2a), calibration (H3-2b), gates (H3-2c) ------------------------------------------


def test_decide_one_paper_and_show_calibration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_filter import _output

    _at_filter(tmp_path)
    code, out, err = run(
        tmp_path,
        "decide",
        "demo",
        "p-abs",
        "include",
        "--criterion",
        "I1",
        "--reason",
        "fits",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    assert "recorded: 1" in out and "p-abs  include  I1" in out
    code, out, err = run(
        tmp_path,
        "decide",
        "demo",
        "p-abs",
        "include",
        "--criterion",
        "I1",
        "--reason",
        "fits",
        "--note",
        "benchmarks count",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    store = ProjectStore.open(tmp_path, "demo")
    assert store.read("decisions")[-1].note == "benchmarks count"
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert "person   p-abs  include  I1  by dana: fits" in out
    assert "calibration: 1 of 2 labelled, 0 compared, agreement -, kappa -" in out
    # the agent waits for the whole sample to be labelled
    _per_paper(
        monkeypatch,
        {"p-abs": [FakeTurn.final(_output(e1="met"))], "p-text": [FakeTurn.final(_output())]},
    )
    code, out, err = run(tmp_path, "run", "demo", "filter", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    assert "stop_reason: needs_labels" in out and "p-text" in out and "status: drafting" in out
    assert "literate decide demo" in out
    run(tmp_path, "decide", "demo", "p-text", "include", "--reason", "fits", capsys=capsys)
    assert run(tmp_path, "run", "demo", "filter", "--runtime", "fake", capsys=capsys)[0] == 0
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert "calibration: 2 of 2 labelled, 2 compared, agreement 0.50, kappa 0.00" in out
    assert "disagree p-abs: agent exclude, person include" in out
    code, out, _ = run(tmp_path, "--json", "show", "demo", "filter", capsys=capsys)
    data = json.loads(out)
    assert data["calibration"]["n"] == 2 and data["human_decisions"][0]["by"] == "dana"


def test_decide_from_a_labels_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _at_filter(tmp_path)
    labels = tmp_path / "filter.yaml"
    labels.write_text(
        "provisional: true\nlabels:\n"
        "  - {paper: p-abs, decision: include, criterion: I1, reason: an LLM benchmark}\n"
        "  - {paper: p-text, decision: exclude, reason: not about LLMs}\n"
    )
    code, out, err = run(tmp_path, "decide", "demo", "--file", str(labels), capsys=capsys)
    assert code == EXIT_OK, err
    assert "recorded: 2" in out and "p-text  exclude  manual" in out
    assert [d.paper_id for d in store.read("decisions")] == ["p-abs", "p-text"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("labels: []\n", "non-empty 'labels' list"),
        ("- a\n", "non-empty 'labels' list"),
        (
            "labels: [{paper: p-abs, decision: include}]\n",
            "label 1 needs paper, decision and reason",
        ),
        ("labels: [{paper: p-abs, decision: include, reason: r, why: x}]\n", "unknown keys: why"),
        ("labels: [\n", "not valid YAML"),
        ("labels: [{paper: p-abs, decision: include, reason: }]\n", "needs text for paper"),
        ("labels: [{paper: null, decision: include, reason: r}]\n", "needs text for paper"),
        ("labels: [{paper: p-abs, decision: [include], reason: r}]\n", "needs text for paper"),
        ("labels: [{paper: p-abs, decision: include, criterion: 0, reason: r}]\n", "needs text"),
        (
            "labels: [{paper: p-abs, decision: include, criterion: false, reason: r}]\n",
            "needs text",
        ),
        ("labels: [{paper: p-abs, decision: include, criterion: '', reason: r}]\n", "criterion ''"),
        (
            "labels:\n  - {paper: p-abs, decision: include, reason: r}\n"
            "  - {paper: p-nope, decision: include, reason: r}\n",
            "row 2 (p-nope): no paper",
        ),
    ],
)
def test_a_bad_labels_file_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, message: str
) -> None:
    store = _at_filter(tmp_path)
    labels = tmp_path / "filter.yaml"
    labels.write_text(text)
    code, _, err = run(tmp_path, "decide", "demo", "--file", str(labels), capsys=capsys)
    assert code == EXIT_USER_ERROR and message in err
    assert store.read("decisions") == []


def test_decide_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _at_filter(tmp_path)
    code, _, err = run(tmp_path, "decide", "demo", "p-abs", "include", capsys=capsys)
    assert code == EXIT_USER_ERROR and "--reason is required" in err
    code, _, err = run(tmp_path, "decide", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "or --file" in err
    code, _, err = run(
        tmp_path, "decide", "demo", "p-abs", "include", "--file", "x.yaml", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "not both" in err
    labels = tmp_path / "labels.yaml"
    labels.write_text("labels:\n  - {paper: p-abs, decision: include, reason: r}\n")
    code, _, err = run(
        tmp_path, "decide", "demo", "--file", str(labels), "--note", "n", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "--note goes with one paper" in err
    code, _, err = run(
        tmp_path,
        "decide",
        "demo",
        "p-abs",
        "include",
        "--reason",
        "r",
        "--by",
        "filter-agent",
        capsys=capsys,
    )
    assert code == EXIT_USER_ERROR and "a person's id" in err
    code, _, err = run(tmp_path, "run", "demo", "filter", "--max-papers", "0", capsys=capsys)
    assert code == EXIT_USER_ERROR and "at least 1" in err


def test_max_papers_is_for_filter_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _at_scoping(tmp_path, capsys)
    code, _, err = run(tmp_path, "run", "demo", "scoping", "--max-papers", "2", capsys=capsys)
    assert code == EXIT_USER_ERROR and "for filter and review only" in err


def test_a_null_criterion_in_a_labels_file_is_manual(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _at_filter(tmp_path)
    labels = tmp_path / "filter.yaml"
    labels.write_text("labels: [{paper: p-abs, decision: include, criterion: null, reason: r}]\n")
    assert run(tmp_path, "decide", "demo", "--file", str(labels), capsys=capsys)[0] == EXIT_OK
    assert store.read("decisions")[0].criterion == "manual"


# ---- confirm, submit, final record (H3-3) --------------------------------------------------------


def _screened_many(tmp_path: Path, papers: int = 31) -> ProjectStore:
    from literate.core.calibration import calibration_sample
    from tests.stages.test_filter import _to_filter
    from tests.stages.test_filter_gates import _decide_all, _run

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    records = tuple(PaperRecord(id=f"p-{n:02d}", title=f"Paper {n}") for n in range(papers))
    _to_filter(flow, start=False, papers=records)
    _decide_all(flow, calibration_sample(flow.store))
    assert _run(flow)[0].ok
    return flow.store


def test_checks_due_confirm_and_approve(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from literate.core.calibration import checks_due

    store = _screened_many(tmp_path)
    due = checks_due(store)
    assert len(due) == 11
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert f"checks due: 11 ({', '.join(due[:10])}, …)" in out
    assert "final: 31 include, 0 exclude, 0 unsure (20 by people)" in out
    code, _, err = run(tmp_path, "approve", "demo", "filter", capsys=capsys)
    assert code == EXIT_USER_ERROR and "11 decisions need a person's check" in err
    code, out, err = run(tmp_path, "confirm", "demo", due[0], capsys=capsys)
    assert code == EXIT_OK, err
    assert "confirmed: 1" in out and f"{due[0]}  include" in out
    code, out, err = run(tmp_path, "confirm", "demo", "--all", "--only", "include", capsys=capsys)
    assert code == EXIT_OK, err
    assert "confirmed: 10" in out and "skipped (already decided by a person):" in out
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert "checks due: none" in out and "(31 by people)" in out
    assert run(tmp_path, "approve", "demo", "filter", capsys=capsys)[0] == EXIT_OK


def test_confirm_and_submit_usage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _at_filter(tmp_path)
    code, _, err = run(tmp_path, "confirm", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "or give --all" in err
    code, _, err = run(tmp_path, "confirm", "demo", "p-abs", "--all", capsys=capsys)
    assert code == EXIT_USER_ERROR and "or give --all" in err
    code, _, err = run(tmp_path, "confirm", "demo", "p-abs", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no current agent decision" in err
    code, _, err = run(tmp_path, "submit", "demo", "scoping", capsys=capsys)
    assert (
        code == EXIT_USER_ERROR
        and "only filter, review and gather.upload can be submitted by hand" in err
    )
    code, _, err = run(tmp_path, "submit", "demo", "filter", capsys=capsys)
    assert code == EXIT_USER_ERROR and "2 of 2 papers have no person's decision" in err
    _label_all(tmp_path, capsys)
    code, out, err = run(tmp_path, "submit", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK, err
    assert "status: awaiting_review" in out and "filter (manual): 2 papers" in out


# ---- review (H4-1c) ------------------------------------------------------------------------------


def test_review_run_and_show_failed_quotes_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_review(flow, start=False, blank=False)
    code, out, _ = run(tmp_path, "show", "demo", "review", capsys=capsys)
    assert "no answers yet" in out and "unanswered: p-long, p-two" in out
    made_up = {**_output()["answers"][0], "quote": "Nothing like this is in the paper at all"}
    _per_paper(
        monkeypatch,
        {"p-long": [FakeTurn.final(_output(Q1=made_up))], "p-two": [FakeTurn.final(_output())]},
    )
    code, out, err = run(
        tmp_path, "--json", "run", "demo", "review", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["status"] == "awaiting_review" and data["answered"] == 2
    assert data["quote_checks"] == {"exact": 1, "fuzzy": 2, "wrong_page": 0, "not_found": 1}
    code, out, _ = run(tmp_path, "show", "demo", "review", capsys=capsys)
    lines = out.splitlines()[2:]
    lines = lines[: next(i for i, line in enumerate(lines) if line.startswith("calibration:"))]
    assert lines[0].startswith("not_found    agent  p-long  Q1  LongBench  (p. 1:")
    assert [line.split()[0] for line in lines] == [
        "not_found",
        "fuzzy",
        "fuzzy",
        "exact",
        "not",
        "not",
    ]
    assert "unanswered" not in out


def test_review_run_failure_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_review(flow, start=False, blank=False)
    _per_paper(
        monkeypatch,
        {
            "p-long": [FakeTurn.failure("HTTP 500"), FakeTurn.failure("HTTP 500")],
            "p-two": [FakeTurn.final(_output())],
        },
    )
    code, out, err = run(
        tmp_path, "run", "demo", "review", "--runtime", "fake", "--max-papers", "5", capsys=capsys
    )
    assert code == EXIT_FAILED and "unanswered: 1 of 2 included papers" in err
    assert "status: failed" in out and "answered: 1" in out


# ---- answer and note (H4-2a) ---------------------------------------------------------------------


def test_answer_note_and_show_sources(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_review import _output, _to_review

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_review(flow, start=False, blank=False)
    _per_paper(
        monkeypatch,
        {"p-long": [FakeTurn.final(_output())], "p-two": [FakeTurn.final(_output())]},
    )
    assert run(tmp_path, "run", "demo", "review", "--runtime", "fake", capsys=capsys)[0] == 0
    code, out, err = run(tmp_path, "answer", "demo", "p-long", "Q2", "--verify", capsys=capsys)
    assert code == EXIT_OK, err
    assert "answer: yes" in out and "quote_check: fuzzy" in out and "by: dana" in out
    code, out, err = run(
        tmp_path,
        "answer",
        "demo",
        "p-two",
        "Q1",
        "--answer",
        "LongBench v2",
        "--quote",
        "We introduce LongBench",
        "--page",
        "1",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    assert "quote_check: exact" in out
    code, out, err = run(tmp_path, "answer", "demo", "p-two", "Q3", "--not-reported", capsys=capsys)
    assert code == EXIT_OK and "answer: not reported" in out
    code, out, err = run(
        tmp_path, "note", "demo", "p-two", "--text", "Check table 3", capsys=capsys
    )
    assert code == EXIT_OK, err
    code, out, _ = run(tmp_path, "show", "demo", "review", capsys=capsys)
    assert "fuzzy        person p-long  Q2  yes" in out
    assert "exact        person p-two  Q1  LongBench v2" in out
    assert "notes: p-two" in out
    assert "unanswered" not in out
    code, out, _ = run(tmp_path, "--json", "show", "demo", "review", capsys=capsys)
    sources = {(a["paper_id"], a["question_id"]): a["source"] for a in json.loads(out)["answers"]}
    assert sources[("p-long", "Q1")] == "agent" and sources[("p-two", "Q3")] == "person"


def test_answer_and_note_usage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.stages.test_review import _to_review

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_review(flow, start=False, blank=False)
    code, _, err = run(tmp_path, "answer", "demo", "p-long", "Q1", capsys=capsys)
    assert code == EXIT_USER_ERROR and "exactly one of" in err
    code, _, err = run(
        tmp_path, "answer", "demo", "p-long", "Q1", "--verify", "--page", "2", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "go with --answer" in err
    code, _, err = run(
        tmp_path, "answer", "demo", "p-long", "Q1", "--not-reported", "--quote", "q", capsys=capsys
    )
    assert code == EXIT_USER_ERROR and "no --quote or --page" in err
    code, _, err = run(tmp_path, "answer", "demo", "p-long", "Q1", "--verify", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no current agent answer" in err
    code, _, err = run(tmp_path, "answer", "demo", "p-long", "Q1", "--answer", "x", capsys=capsys)
    assert code == EXIT_USER_ERROR and "needs a quote and a page" in err
    code, _, err = run(tmp_path, "note", "demo", "p-long", capsys=capsys)
    assert code == EXIT_USER_ERROR and "--text or --file" in err
    note = tmp_path / "note.md"
    note.write_text("From a file\n")
    code, _, err = run(tmp_path, "note", "demo", "p-long", "--file", str(note), capsys=capsys)
    assert code == EXIT_OK, err
    assert flow.store.read_note("p-long") == "From a file\n"


def test_show_review_counts_a_paper_answered_by_people(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.stages.test_review import _to_review

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_review(flow, start=False, blank=False)
    rows = [
        ("p-two", "Q1", True, "LongBench", "We introduce LongBench", 1),
        ("p-two", "Q2", False, "", None, None),
        ("p-two", "Q3", False, "", None, None),
    ]
    flow.answer(rows, by="dana")
    code, out, _ = run(tmp_path, "show", "demo", "review", capsys=capsys)
    assert "unanswered: p-long" in out and "p-two" not in out.split("unanswered:")[1]


# ---- review calibration, gate and manual path (H4-2b) --------------------------------------------


def test_review_waits_for_verification_then_approves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.answers import review_calibration_sample
    from tests.stages.test_review import _output
    from tests.stages.test_review_gates import _flow

    flow = _flow(tmp_path, papers=7)
    flow.store.update_meta()  # the CLI opens the same folder
    turns = {p: [FakeTurn.final(_output())] for p in flow.store.list_papers()}
    _per_paper(monkeypatch, turns)
    code, out, err = run(tmp_path, "run", "gates", "review", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    sample = review_calibration_sample(flow.store)
    assert "stop_reason: needs_verification" in out and "status: drafting" in out
    assert f"to check: {', '.join(sample)}" in out and "literate answer gates" in out
    code, out, _ = run(tmp_path, "show", "gates", "review", capsys=capsys)
    assert "calibration: 0 of 5 sample papers checked, 0 answers compared, agreement -" in out
    for paper in sample:
        for q in ("Q1", "Q2", "Q3"):
            assert run(tmp_path, "answer", "gates", paper, q, "--verify", capsys=capsys)[0] == 0
    code, out, err = run(tmp_path, "run", "gates", "review", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK and "stop_reason: completed" in out, err
    code, out, _ = run(tmp_path, "show", "gates", "review", capsys=capsys)
    assert "calibration: 5 of 5 sample papers checked, 15 answers compared, agreement 1.00" in out
    assert "checks due: none" in out
    assert run(tmp_path, "approve", "gates", "review", capsys=capsys)[0] == EXIT_OK


def test_submit_review_by_hand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.stages.test_review_gates import _flow

    flow = _flow(tmp_path, papers=1)
    code, _, err = run(tmp_path, "submit", "gates", "review", capsys=capsys)
    assert code == EXIT_USER_ERROR and "lack a person's answer" in err
    flow.answer([("p-00", q, False, "", None, None) for q in ("Q1", "Q2", "Q3")], by="dana")
    code, out, err = run(tmp_path, "submit", "gates", "review", capsys=capsys)
    assert code == EXIT_OK, err
    assert "review (manual): 1 paper answered by people" in out
    code, _, err = run(tmp_path, "submit", "gates", "synthesis", capsys=capsys)
    assert code == EXIT_USER_ERROR and "only filter, review and gather.upload" in err


# ---- synthesis (H4-3b) ---------------------------------------------------------------------------


def test_synthesis_run_show_and_sign_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.core.test_synthesis import _output
    from tests.stages.test_synthesis import to_synthesis

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    to_synthesis(flow)
    code, out, _ = run(tmp_path, "show", "demo", "review", capsys=capsys)
    assert "calibration: not needed (no agent answers)" in out
    code, out, _ = run(tmp_path, "show", "demo", "synthesis", capsys=capsys)
    assert "nothing to show: no report yet" in out
    _fake(monkeypatch, FakeTurn.final(_output()))
    code, out, err = run(
        tmp_path, "--json", "run", "demo", "synthesis", "--runtime", "fake", capsys=capsys
    )
    assert code == EXIT_OK, err
    data = json.loads(out)
    assert data["status"] == "awaiting_review" and data["report_version"] == 1
    assert (data["themes"], data["cited"]) == (1, 2)
    code, out, _ = run(tmp_path, "show", "demo", "synthesis", capsys=capsys)
    assert "document: report" in out and "# Demo: literature review report" in out
    code, out, err = run(tmp_path, "approve", "demo", "synthesis", capsys=capsys)
    assert code == EXIT_OK, err
    assert ProjectFlow.open(tmp_path, "demo").machine.is_done


def test_synthesis_run_failure_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages.test_synthesis import to_synthesis

    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    to_synthesis(flow)
    _fake(monkeypatch, FakeTurn.final({"overview": "x", "questions": []}))
    code, out, err = run(tmp_path, "run", "demo", "synthesis", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_FAILED and "invalid_output" in err and "status: failed" in out


# ---- export (H4-4b) ------------------------------------------------------------------------------


def test_export_writes_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _at_filter(tmp_path)
    code, out, err = run(tmp_path, "export", "demo", capsys=capsys)
    assert code == EXIT_OK, err
    assert "files: reports/prisma.json, reports/prisma.md, reports/references.bib" in out
    assert "screened: 0; excluded: 0; unsure: 0" in out and "included: 0" in out
    code, out, _ = run(tmp_path, "--json", "export", "demo", capsys=capsys)
    assert json.loads(out)["prisma"]["screening"]["screened"] == 0


def test_merge_retries_a_failed_merge_and_status_shows_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.stages import test_search as search

    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    search._to_gather_search(flow, search.SEEDS)
    search._planned(flow, CostTracker(flow.store, budget_usd=5.0))
    flow.approve_queries(by="dana")
    search.run_searches(flow, search.Provider())

    def full_disk(record: PaperRecord) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(ProjectStore, "write_paper", lambda self, record: full_disk(record))
    flow.approve("gather.search", by="dana")
    code, out, _ = run(tmp_path, "merge", "demo", "--by", "dana", capsys=capsys)
    assert code == EXIT_FAILED and "plan version 1: failed again" in out
    code, out, _ = run(tmp_path, "status", "demo", capsys=capsys)
    assert "failed_merges: plan_version 1 (retry with `literate merge`)" in out
    monkeypatch.undo()
    code, out, err = run(tmp_path, "merge", "demo", "--by", "dana", capsys=capsys)
    assert code == EXIT_OK and "plan version 1: merged" in out, err
    code, out, _ = run(tmp_path, "status", "demo", capsys=capsys)
    assert "failed_merges: none" in out
    code, out, _ = run(tmp_path, "merge", "demo", "--by", "dana", capsys=capsys)
    assert code == EXIT_OK and "no failed merges to retry" in out


def test_amend_the_adopted_protocol(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.core.test_amend import _text
    from tests.stages.test_review import _to_review

    _to_review(ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping"))
    amended = tmp_path / "amended.yaml"
    amended.write_text(_text(review_question="How are LLMs tested on long inputs?"))
    code, out, err = run(
        tmp_path,
        "--json",
        "amend",
        "demo",
        str(amended),
        "--reason",
        "Wording.",
        "--by",
        "dana",
        capsys=capsys,
    )
    assert code == EXIT_OK, err
    facts = json.loads(out)
    assert facts["amended"] == "v1 -> v2" and facts["went_back_to"] is None
    assert facts["changes"]["review_question"] is True and facts["checkpoint"] == "review"
    code, _, err = run(
        tmp_path,
        "amend",
        "demo",
        str(amended),
        "--reason",
        "Again.",
        "--by",
        "dana",
        capsys=capsys,
    )
    assert code == EXIT_USER_ERROR and "changes nothing" in err
    assert ProjectStore.open(tmp_path, "demo").meta.protocol_version == 2
    code, out, _ = run(tmp_path, "show", "demo", "scoping", capsys=capsys)
    assert code == EXIT_OK and "amended v1 -> v2 by dana: Wording." in out
    new(tmp_path, capsys, slug="early")  # not even at scoping yet
    code, _, err = run(
        tmp_path,
        "amend",
        "early",
        str(amended),
        "--reason",
        "Why.",
        "--by",
        "dana",
        capsys=capsys,
    )
    assert code == EXIT_USER_ERROR and "edit the draft instead" in err


# ---- searching switched off (H2-16a) ---------------------------------------------------------


@pytest.mark.search_off
@pytest.mark.parametrize("checkpoint", ["gather.search", "gather.snowball"])
def test_run_a_search_step_is_refused_while_searching_is_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], checkpoint: str
) -> None:
    store = new(tmp_path, capsys)
    before = store.read("events")
    code, _, err = run(tmp_path, "run", "demo", checkpoint, capsys=capsys)
    assert code == EXIT_USER_ERROR
    assert "searching is switched off" in err
    assert ProjectStore.open(tmp_path, "demo").read("events") == before


@pytest.mark.search_off
def test_approve_queries_is_refused_while_searching_is_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new(tmp_path, capsys)
    code, _, err = run(tmp_path, "approve-queries", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR
    assert "switched off" in err


@pytest.mark.search_off
def test_status_says_searching_is_off(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new(tmp_path, capsys)
    code, out, _ = run(tmp_path, "status", "demo", capsys=capsys)
    assert code == EXIT_OK
    assert "search: off (papers are added by upload)" in out.splitlines()


# ---- try-criteria (H7-2a) -------------------------------------------------------------------


def test_try_criteria_prints_each_paper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.protocol import protocol_to_yaml
    from tests.stages.test_filter import PAPERS, PROTOCOL, _output

    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    flow.approve("project", by="dana")
    for paper in PAPERS:
        store.write_paper(paper)
    flow.start_drafting("scoping", by="scoping-agent")
    store.write_version("protocol", protocol_to_yaml(PROTOCOL))
    flow.submit("scoping", by="scoping-agent")
    monkeypatch.setattr(
        "literate.cli.make_runtime",
        lambda name, tracker, **kw: FakeRuntime([FakeTurn.final(_output())], tracker),
    )
    code, out, err = run(tmp_path, "try-criteria", "demo", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    assert "protocol_version: 1" in out
    assert "- p-abs: include (I1,E1)" in out and "- p-text: include (I1,E1)" in out
    assert ProjectStore.open(tmp_path, "demo").read("decisions") == []


def test_try_criteria_is_refused_before_a_draft(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new(tmp_path, capsys)
    code, _, err = run(tmp_path, "try-criteria", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "awaits review" in err


# ---- draft-guide and adopt-guide (H3-4b) -----------------------------------------------------


def test_draft_guide_then_adopt_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.guide import adopted_guide
    from tests.stages.test_filter import _to_filter
    from tests.stages.test_guide_agent import RULE

    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    _to_filter_from_project(flow, _to_filter)
    flow.decide([("p-abs", "include", "I1", "an LLM benchmark")], by="dana")
    monkeypatch.setattr(
        "literate.cli.make_runtime",
        lambda name, tracker, **kw: FakeRuntime([FakeTurn.final({"rules": [RULE]})], tracker),
    )
    code, out, err = run(tmp_path, "draft-guide", "demo", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    assert "guide_version: 1" in out and "rules: 1" in out
    assert "literate adopt-guide demo 1" in out
    assert adopted_guide(ProjectStore.open(tmp_path, "demo")) is None
    code, out, err = run(tmp_path, "adopt-guide", "demo", "1", capsys=capsys)
    assert code == EXIT_OK, err and "adopted: 1" in out
    assert adopted_guide(ProjectStore.open(tmp_path, "demo")).version == 1  # type: ignore[union-attr]
    code, _, err = run(tmp_path, "adopt-guide", "demo", "7", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no screening guide version 7" in err


def test_draft_guide_is_refused_before_filter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new(tmp_path, capsys)
    code, _, err = run(tmp_path, "draft-guide", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "drafted at filter" in err


def _to_filter_from_project(flow: ProjectFlow, to_filter: Any) -> None:
    """``_to_filter`` for a project ``new`` created (its project checkpoint awaits review)."""
    to_filter(flow, start=False)


# ---- next-round (H3-5a) ----------------------------------------------------------------------


def test_next_round_picks_papers_to_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.calibration import seeded_order
    from tests.stages.test_filter import PAPERS, _output, _to_filter
    from tests.stages.test_learning import MORE

    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    first = seeded_order("demo:protocol-v1", store.list_papers())[:5]
    flow.decide([(p, "include", "I1", "fits") for p in first], by="dana")
    monkeypatch.setattr(
        "literate.cli.make_runtime",
        lambda name, tracker, **kw: FakeRuntime([FakeTurn.final(_output())], tracker),
    )
    code, out, err = run(tmp_path, "next-round", "demo", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    assert "round: 2" in out and "tried: 40" in out and "picked: " in out


def test_next_round_waits_for_the_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.stages.test_filter import PAPERS, _to_filter
    from tests.stages.test_learning import MORE

    flow = ProjectFlow(new(tmp_path, capsys))
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    code, _, err = run(tmp_path, "next-round", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "label the 5 chosen papers first" in err


# ---- accept-check and the blind check in show (H3-6a) ----------------------------------------


@pytest.mark.blind_check
def test_show_filter_names_the_check_and_accept_check_goes_ahead(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from literate.stages.filter import run_filter
    from tests.stages.test_filter import PAPERS, _to_filter
    from tests.stages.test_holdout import _agent, _check_papers, _label_as_agent
    from tests.stages.test_learning import MORE, _seeded

    flow = ProjectFlow(new(tmp_path, capsys))
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    _label_as_agent(flow, _seeded(flow)[:20])
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK and "blind check: pending, papers " in out
    code, _, err = run(tmp_path, "accept-check", "demo", "--reason", "x", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no failed blind check" in err
    _label_as_agent(flow, _check_papers(flow), agree=False)
    run_filter(flow, *_agent(flow))
    code, out, err = run(
        tmp_path, "accept-check", "demo", "--reason", "borderline papers", capsys=capsys
    )
    assert code == EXIT_OK, err
    assert "accepted: borderline papers" in out
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert "blind check: accepted" in out


# ---- rescreen (H3-7a) ------------------------------------------------------------------------


def test_rescreen_with_the_adopted_guide(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from literate.core.calibration import calibration_sample
    from literate.core.guide import write_guide
    from literate.stages.filter import run_filter
    from tests.stages.test_filter import PAPERS, _output, _to_filter
    from tests.stages.test_learning import MORE
    from tests.stages.test_overturns import _agent

    store = new(tmp_path, capsys)
    flow = ProjectFlow(store)
    _to_filter(flow, start=False, papers=PAPERS + MORE)
    flow.decide([(p, "include", "I1", "fits") for p in calibration_sample(store)], by="dana")
    assert run_filter(flow, *_agent(flow)).ok
    code, _, err = run(tmp_path, "rescreen", "demo", capsys=capsys)
    assert code == EXIT_USER_ERROR and "no screening guide is adopted" in err
    write_guide(store, [{"criterion": "general", "text": "Surveys are out."}], by="dana")
    monkeypatch.setattr(
        "literate.cli.make_runtime",
        lambda name, tracker, **kw: FakeRuntime([FakeTurn.final(_output())], tracker),
    )
    code, out, err = run(tmp_path, "rescreen", "demo", "--runtime", "fake", capsys=capsys)
    assert code == EXIT_OK, err
    assert "stale: 30" in out and "rescreened: 30" in out and "status: awaiting_review" in out
