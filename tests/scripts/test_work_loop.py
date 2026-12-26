"""The work loop's scripts (issue #463, H9-4): note files, the backlog file and the landing rule."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notes, backlog, land = _load("notes"), _load("backlog"), _load("land")

SHA = "0123abc4567"
ROW = "| 2026-12-21 | a decision | a reason | assumed (H9-4) |"


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "changes").mkdir()
    (tmp_path / "decisions").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "changes" / "README.md").write_text("# notes\n")
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n- old entry\n")
    (tmp_path / "docs" / "DECISIONS.md").write_text(
        "| Date | Decision | Reason | By |\n|---|---|---|---|\n"
    )
    return tmp_path


def test_collect_moves_notes_into_the_documents_and_removes_them(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    (root / "changes" / "12.md").write_text("- twelve\n")
    (root / "changes" / "30.md").write_text("- thirty\n")
    (root / "decisions" / "30.md").write_text(ROW + "\n")
    earlier = ROW.replace("a decision", "an earlier decision")
    (root / "decisions" / "9.md").write_text(earlier + "\n")
    (root / "changes" / "misc.md").write_text("- unnumbered\n")
    assert notes.collect(root) == 5
    changelog = (root / "CHANGELOG.md").read_text()
    assert changelog == (
        "# Changelog\n\n## Unreleased\n- thirty\n- twelve\n- unnumbered\n- old entry\n"
    )
    # the changelog reads newest first, the decision log oldest first (#638): 9 before 30
    log = (root / "docs" / "DECISIONS.md").read_text()
    assert log.endswith("|---|---|---|---|\n" + earlier + "\n" + ROW + "\n")
    assert sorted(p.name for p in (root / "changes").iterdir()) == ["README.md"]
    assert list((root / "decisions").iterdir()) == []
    assert notes.collect(root) == 0  # nothing left: the documents are untouched
    assert (root / "CHANGELOG.md").read_text() == changelog


@pytest.mark.parametrize(
    ("folder", "text", "message"),
    [
        ("changes", "", "empty"),
        ("changes", "no dash\n", "starts with"),
        ("decisions", "", "empty"),
        ("decisions", "| 2026-12-21 | only | three |\n", "4 columns"),
        ("decisions", "| today | a | b | c |\n", "date"),
        ("decisions", "| 2026-12-21 | a |  | c |\n", "empty column"),
        ("decisions", "not a row\n", "not a table row"),
    ],
)
def test_a_malformed_note_is_rejected_and_nothing_is_written(
    tmp_path: Path, folder: str, text: str, message: str
) -> None:
    root = _repo(tmp_path)
    (root / "changes" / "1.md").write_text("- fine\n")
    (root / folder / "2.md").write_text(text)
    before = (root / "CHANGELOG.md").read_text()
    with pytest.raises(notes.NoteError, match=message):
        notes.check(root)
    with pytest.raises(notes.NoteError, match=message):
        notes.collect(root)
    assert (root / "CHANGELOG.md").read_text() == before
    assert (root / "changes" / "1.md").exists()


def test_an_escaped_pipe_does_not_split_a_decision_cell() -> None:
    assert notes.cells(r"| 2026-12-21 | a \| b | why | who |")[1] == r"a \| b"


def test_the_repository_note_files_are_well_formed() -> None:
    notes.check(ROOT)


def _item(item_id: str, status: str = "todo", deps: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": item_id,
        "title": "t",
        "milestone": "H9",
        "status": status,
        "depends_on": deps or [],
    }


def test_next_lists_only_todo_items_whose_dependencies_are_done() -> None:
    items = backlog.validate(
        [
            _item("A", "done"),
            _item("B", "open"),
            _item("C", deps=["A"]),
            _item("D", deps=["A", "B"]),
            _item("E", "blocked"),
            _item("F"),
        ]
    )
    assert [i["id"] for i in backlog.ready(items)] == ["C", "F"]


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([_item("A", deps=["Z"])], "unknown item"),
        ([_item("A", deps=["B"]), _item("B", deps=["A"])], "cycle"),
        ([_item("A", "started")], "unknown status"),
        ([_item("A"), _item("A")], "twice"),
        ([{"id": "A", "milestone": "H9", "status": "todo"}], "'title' is required"),
        ([{**_item("A"), "owner": "x"}], "unknown field"),
        ([{**_item("A"), "issue": "12"}], "is a number"),
    ],
)
def test_check_rejects_a_broken_backlog(items: list[Any], message: str) -> None:
    with pytest.raises(backlog.BacklogError, match=message):
        backlog.validate(items)


def test_the_repository_backlog_is_valid_and_has_work_to_start() -> None:
    items = backlog.load(ROOT / "docs" / "backlog.yaml")
    assert {i["milestone"] for i in items} == {"H9", "H10", "H11", "H12", "H13", "H14"}
    # every todo item can start, or waits down its chain on work in progress: none is stuck
    # (dependencies followed transitively, and a blocked one counts as stuck: #780)
    assert backlog.stuck(items) == []


def test_stuck_follows_dependencies_down_the_chain_and_stops_at_a_blocked_one() -> None:
    def item(id_: str, status: str, *deps: str) -> dict[str, Any]:
        return {"id": id_, "status": status, "depends_on": list(deps)}

    def names(items: list[dict[str, Any]]) -> list[str]:
        return [i["id"] for i in backlog.stuck(items)]

    # c waits on b, which waits on a, in progress: not stuck, though a is no direct dependency
    assert names([item("a", "open"), item("b", "todo", "a"), item("c", "todo", "b")]) == []
    # b's dependencies are done, so b is ready, and c waits on it
    assert names([item("a", "done"), item("b", "todo", "a"), item("c", "todo", "b")]) == []
    # a blocked item anywhere down the chain: both waiting items are stuck
    chain = [item("a", "blocked"), item("b", "todo", "a"), item("c", "todo", "b")]
    assert names(chain) == ["b", "c"]
    # an open item that waits on a blocked one: what waits on it is stuck too
    assert names([item("a", "blocked"), item("b", "open", "a"), item("c", "todo", "b")]) == ["c"]
    # a ready item itself is never stuck
    assert names([item("a", "done"), item("b", "todo", "a")]) == []


def test_set_changes_one_item_and_keeps_the_file_valid(tmp_path: Path) -> None:
    path = tmp_path / "backlog.yaml"
    shutil.copy(ROOT / "docs" / "backlog.yaml", path)
    backlog.set_status(path, "H10-1", "open", 500, None)
    backlog.set_status(path, "H10-1", "done", None, 501)
    item = next(i for i in backlog.load(path) if i["id"] == "H10-1")
    assert (item["status"], item["issue"], item["pr"]) == ("done", 500, 501)
    others = [i for i in backlog.load(path) if i["id"] != "H10-1"]
    assert others == [i for i in backlog.load(ROOT / "docs" / "backlog.yaml") if i["id"] != "H10-1"]
    with pytest.raises(backlog.BacklogError, match="unknown item"):
        backlog.set_status(path, "H99-1", "done", None, None)
    with pytest.raises(backlog.BacklogError, match="unknown status"):
        backlog.set_status(path, "H10-1", "merged", None, None)


def _pr(
    verdicts: list[tuple[str, str]], checks: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    comments = [
        {
            "body": f"REVIEW VERDICT: {v}\nRound: 1\n\n_Reviewed by x._\nReviewed commit: {SHA}\n",
            "createdAt": at,
        }
        for v, at in verdicts
    ]
    comments.append({"body": "Round 1 findings: fixed", "createdAt": "2026-12-21T09:00:00Z"})
    green = [{"name": "check", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    return {
        "comments": comments,
        "statusCheckRollup": green if checks is None else checks,
    }


def test_an_approved_green_pr_lands_with_a_small_fix_after_the_approval() -> None:
    pr = _pr([("CHANGES_REQUESTED", "2026-12-21T10:30:00Z"), ("APPROVE", "2026-12-21T11:00:00Z")])
    assert land.reviewed_commit(pr) == SHA
    assert land.decide(pr, 80) == (True, "approved and CI is green")


def test_a_pr_does_not_land_without_an_approval() -> None:
    assert "no review verdict" in land.decide(_pr([]), 0)[1]
    pr = _pr([("APPROVE", "2026-12-21T10:30:00Z"), ("CHANGES_REQUESTED", "2026-12-21T11:00:00Z")])
    ok, reason = land.decide(pr, 0)
    assert not ok and "CHANGES_REQUESTED" in reason


def test_a_pr_whose_reviewed_commit_is_unknown_does_not_land() -> None:
    """A rebase or amend after the approval: nothing can be compared, so nothing is merged."""
    pr = _pr([("APPROVE", "2026-12-21T11:00:00Z")])
    ok, reason = land.decide(pr, None)
    assert not ok and "cannot tell what changed" in reason
    pr["comments"][0]["body"] = "REVIEW VERDICT: APPROVE\nRound: 1"  # a verdict naming no commit
    assert land.reviewed_commit(pr) is None
    ok, reason = land.decide(pr, 0)
    assert not ok and "cannot tell what changed" in reason


def test_the_scripts_name_and_read_the_reviewed_commit() -> None:
    assert "Reviewed commit: %s" in (ROOT / "scripts" / "review.sh").read_text()
    script = (ROOT / "scripts" / "land.sh").read_text()
    assert "LINES=unknown" in script and "|| LINES=unknown" in script


def test_set_reports_an_item_whose_line_it_cannot_find(tmp_path: Path) -> None:
    path = tmp_path / "backlog.yaml"
    path.write_text('items:\n  - {id: "A.1", title: t, milestone: H9, status: todo}\n')
    with pytest.raises(backlog.BacklogError, match="was not found"):
        backlog.set_status(path, "A.1", "done", None, None)


def test_a_large_change_after_the_approval_needs_another_review() -> None:
    ok, reason = land.decide(_pr([("APPROVE", "2026-12-21T11:00:00Z")]), 81)
    assert not ok and "review again" in reason


@pytest.mark.parametrize(
    ("checks", "message"),
    [
        ([], "has not reported"),
        ([{"name": "check", "status": "IN_PROGRESS", "conclusion": ""}], "has not finished"),
        ([{"name": "check", "status": "COMPLETED", "conclusion": "FAILURE"}], "is FAILURE"),
        (
            [
                {"name": "check", "status": "COMPLETED", "conclusion": "SUCCESS"},
                {"name": "e2e", "status": "COMPLETED", "conclusion": "CANCELLED"},
            ],
            "'e2e' is CANCELLED",
        ),
    ],
)
def test_a_pr_does_not_land_unless_ci_is_green(checks: list[dict[str, str]], message: str) -> None:
    ok, reason = land.decide(_pr([("APPROVE", "2026-12-21T11:00:00Z")], checks), 0)
    assert not ok and message in reason


@pytest.mark.parametrize(
    ("body", "issue"),
    [
        ("Closes #12\n\n## What changed", "12"),
        ("Part of #34\n\n## What changed", "34"),  # a stacked PR (#558)
        ("Part of #34.\n\nCloses #12", "12"),  # the issue it closes wins
        ("No issue named here", ""),
    ],
)
def test_review_finds_the_issue_of_a_stacked_pr(tmp_path: Path, body: str, issue: str) -> None:
    script = (ROOT / "scripts" / "review.sh").read_text()
    start = script.index("ISSUE=\"$(grep -oiE '(closes|fixes|resolves)")
    end = script.index("fi\n", start) + 3
    (tmp_path / "pr.md").write_text(body + "\n")
    lines = f'WORK="{tmp_path}"\n{script[start:end]}printf "%s" "$ISSUE"\n'
    found = subprocess.run(["bash", "-c", lines], capture_output=True, text=True, check=True)
    assert found.stdout == issue


def test_review_reads_ci_by_default_and_runs_make_check_only_when_asked() -> None:
    script = (ROOT / "scripts" / "review.sh").read_text()
    assert 'CHECK_MODE="${REVIEW_CHECK:-ci}"' in script
    ci, local = (
        script.index('if [[ "$CHECK_MODE" == ci ]]; then\n  # Wait'),
        script.index("make check )"),
    )
    assert ci < local and 'elif [[ -f "$WT/Makefile" ]]' in script[ci:local]
    # a pending result (exit 8) or checks not yet registered is waited out, never handed over
    assert "CHECK_STATUS -ne 8" in script and "exit status: n/a" in script
    assert script.index("no checks reported") < script.index("SECONDS >= APPEAR_BY")
    assert "--watch" not in script
    assert "(pass|fail|skipping|cancel)" in script  # a GitHub error is not a CI result
    assert "pushed during the wait" in script
    prompt = (ROOT / "prompts" / "review.md").read_text()
    assert "REVIEW_CHECK=local" in prompt and "no further round" in prompt


def test_land_script_asks_the_rule_before_merging() -> None:
    script = (ROOT / "scripts" / "land.sh").read_text()
    assert script.index('land.py" decide') < script.index("gh pr merge")
    assert "--squash --delete-branch" in script


def test_agents_describes_the_loop() -> None:
    text = (ROOT / "AGENTS.md").read_text()
    for phrase in (
        "changes/<issue>.md",
        "decisions/<issue>.md",
        "Contract first",
        "scripts/land.sh",
        "docs/backlog.yaml",
        "REVIEW_CHECK=local",
        "there is no further round",
    ):
        assert phrase in text, phrase
