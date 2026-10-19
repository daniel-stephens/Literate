"""The command line (issue H0-8)."""

import json
from pathlib import Path

import pytest

from literate import __version__
from literate.cli import EXIT_NOT_YET, EXIT_OK, EXIT_USER_ERROR, NOT_YET, main
from literate.core.machine import AUTO_APPROVE_ENV
from literate.core.models import CostRecord, Decision
from literate.core.store import ProjectStore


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
        "status": "awaiting_review",
        "done": False,
        "papers": 0,
        "decisions": 0,
        "answers": 0,
        "spent_usd": 0.0,
        "send_back_notes": [],
    }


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
    # other checkpoints show the brief with a note
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK and "no draft format yet" in out and "# Brief: Demo" in out
    store.write_version("brief", "# Brief\nabout LLM evaluation")
    code, out, _ = run(tmp_path, "--json", "show", "demo", "gather.search", capsys=capsys)
    data = json.loads(out)
    assert data["document"] == "brief" and data["version"] == 2 and "about LLM" in data["text"]
    assert "note" in data
    # a project with its brief folder emptied says so
    for file in (store.path / "brief").iterdir():
        file.unlink()
    code, out, _ = run(tmp_path, "show", "demo", "filter", capsys=capsys)
    assert code == EXIT_OK and "nothing to show: the project has no brief yet" in out
    code, _, err = run(tmp_path, "show", "demo", "nope", capsys=capsys)
    assert code == EXIT_USER_ERROR and "unknown checkpoint" in err


# ---- the rest -----------------------------------------------------------------------------------


def test_not_yet_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name, item in NOT_YET.items():
        code, out, err = run(tmp_path, name, "demo", "scoping", "--whatever", capsys=capsys)
        assert code == EXIT_NOT_YET and out == "", name
        assert "not implemented yet" in err and item.split(" ")[0] in err, name
    assert set(NOT_YET) == {"run", "chat", "export", "eval"}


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
