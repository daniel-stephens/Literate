"""The scoping agent with the fake runtime (issue H1-2b): happy path, send-back, tool error,
invalid output, runtime failures, budget, and adopting the protocol on approval."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from literate.core.attachments import add_attachment
from literate.core.brief import EMPTY_QUESTION, section
from literate.core.flow import PROTOCOL_ADOPTED, PROTOCOL_FAILED, ProjectFlow
from literate.core.machine import TransitionError
from literate.core.protocol import ProtocolError, protocol_from_yaml
from literate.runtime.base import AgentResult, AgentTask, Message, ToolCall, ToolExecutor
from literate.runtime.cost import CostTracker
from literate.runtime.fake import FakeRuntime, FakeTurn
from literate.skills import method_for
from literate.stages.base import AGENT_RUN, NOTES_HEADING
from literate.stages.scoping import AGENT_ID, MAX_UPLOAD_CHARS, revise_scoping, run_scoping
from literate.tools.allowlists import allowed_tools

HUMAN = "dana"


EXTRACT: dict[str, Any] = {"kind": "extract", "serves": ["RQ1"]}
"""What a drafted question adds: its kind and the research questions it serves."""


def _output(**changes: Any) -> dict[str, Any]:
    output: dict[str, Any] = {
        "review_question": "How are LLMs evaluated on long-document reasoning?",
        "research_questions": ["Which benchmarks are used, and are they open?"],
        "questions": [
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {"text": "Is the benchmark released?", "answer_type": "yes_no", **EXTRACT},
        ],
        "inclusion": ["Evaluates an LLM"],
        "exclusion": ["Written in a language other than English"],
        "recommendation": {"review_type": "scoping", "reason": "A mapping question."},
        "clarifying_questions": ["Should multimodal documents count?", "Any date limit?"],
    }
    output.update(changes)
    return output


@pytest.fixture
def flow(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo review", "scoping")
    flow.approve("project", by=HUMAN)
    return flow


@pytest.fixture
def tracker(flow: ProjectFlow) -> CostTracker:
    return CostTracker(flow.store, budget_usd=5.0)


def _run(flow: ProjectFlow, tracker: CostTracker, *turns: FakeTurn, **kw: Any) -> Any:
    runtime = FakeRuntime(list(turns), tracker)
    return run_scoping(flow, runtime, tracker, **kw), runtime


def _events(flow: ProjectFlow, kind: str) -> list[Any]:
    return [e for e in flow.store.read("events") if e.kind == kind]


# ---- happy path ----------------------------------------------------------------------------------


def test_happy_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    store = flow.store
    store.add_file("notes.md", b"We care about narrative QA over whole books.")
    store.add_file("paper.pdf", b"%PDF-1.4")
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and outcome.protocol_version == 1 and outcome.stop_reason == "completed"
    assert flow.machine.current_checkpoint == "scoping"
    assert flow.machine.status == "awaiting_review"
    latest = store.read_latest("protocol")
    assert latest is not None and latest[0] == 1
    protocol = protocol_from_yaml(latest[1])
    assert [q.id for q in protocol.questions] == ["Q1", "Q2"]
    assert protocol.recommendation is not None
    # the clarifying questions go to the chat, from the agent
    chat = store.read("chat")
    assert [(m.role, m.text, m.stage) for m in chat] == [
        ("agent", "Should multimodal documents count?", "scoping"),
        ("agent", "Any date limit?", "scoping"),
    ]
    # the submit summary and the run record
    submit = _events(flow, "stage.submit")[-1]
    assert submit.by == AGENT_ID
    assert submit.data["summary"] == (
        "protocol v1: 2 questions, 1 inclusion and 1 exclusion criteria; recommends scoping"
    )
    (run,) = _events(flow, AGENT_RUN)
    assert run.data["runtime"] == "fake" and run.data["stop_reason"] == "completed"
    assert run.data["usage_known"] is True
    assert run.data["turns"] == 1 and run.data["tokens_in"] == 100
    assert run.data["cost_usd"] == outcome.cost_usd
    assert len(store.read("costs")) == 1
    # what the agent saw: the brief, the text upload, the other upload by name, scoping tools only
    (task,) = runtime.tasks
    assert "# Brief: Demo review" in task.system
    first = task.messages[0].content
    assert "narrative QA over whole books" in first and "paper.pdf" in first
    assert "%PDF" not in first and "previous draft" not in first
    names = {t.name for t in task.tools}
    assert names <= allowed_tools("scoping") and "approve" not in names
    assert task.stage == "scoping"


def test_long_uploads_are_cut(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.store.add_file("a.txt", b"x" * (MAX_UPLOAD_CHARS + 10))
    flow.store.add_file("b.txt", b"second")
    _, runtime = _run(flow, tracker, FakeTurn.final(_output()))
    first = runtime.tasks[0].messages[0].content
    assert first.count("x") >= MAX_UPLOAD_CHARS and "[… cut" in first
    assert "second" not in first and "b.txt" in first  # over the limit: listed by name only


def test_question_lists_are_merged(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.store.add_file("mine.txt", b"- Which benchmark is used?\n- Who funded the work?\n")
    outcome, runtime = _run(
        flow, tracker, FakeTurn.final(_output()), question_files=["mine.txt"], request="Be brief."
    )
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "Who funded the work?" in first and "Be brief." in first
    assert first.count("Who funded the work?") == 1  # not shown again as a text upload
    assert "Upload: mine.txt" not in first
    assert [(m.role, m.text) for m in flow.store.read("chat")[:1]] == [("user", "Be brief.")]
    latest = flow.store.read_latest("protocol")
    assert latest is not None
    questions = protocol_from_yaml(latest[1]).questions
    assert [(q.id, q.source, q.duplicate_of) for q in questions] == [
        ("Q1", "user", None),
        ("Q2", "user", None),
        ("Q3", "agent", "Q1"),
        ("Q4", "agent", None),
    ]


@pytest.mark.parametrize("request_text", ["", "   "])
def test_a_blank_request_writes_no_chat_message(
    flow: ProjectFlow, tracker: CostTracker, request_text: str
) -> None:
    outcome, _ = _run(flow, tracker, FakeTurn.final(_output()), request=request_text)
    assert outcome.ok
    assert [m for m in flow.store.read("chat") if m.role == "user"] == []


def test_bad_question_list_raises_before_anything(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.store.add_file("empty.txt", b"\n\n")
    events = len(flow.store.read("events"))
    runtime = FakeRuntime([FakeTurn.final(_output())], tracker)
    with pytest.raises(ProtocolError, match="no questions"):
        run_scoping(flow, runtime, tracker, question_files=["empty.txt"])
    assert runtime.tasks == [] and len(flow.store.read("events")) == events
    assert flow.machine.status == "not_started"


# ---- send back -----------------------------------------------------------------------------------


def test_sent_back_path(flow: ProjectFlow, tracker: CostTracker) -> None:
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    flow.send_back("scoping", "add a question on input length", by=HUMAN)
    second = _output(
        questions=[
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {"text": "How long are the inputs?", "answer_type": "number", **EXTRACT},
        ]
    )
    outcome, runtime = _run(flow, tracker, FakeTurn.final(second))
    assert outcome.ok and outcome.protocol_version == 2
    (task,) = runtime.tasks
    assert NOTES_HEADING in task.system and "add a question on input length" in task.system
    assert "protocol v1 (read_protocol)" in task.messages[0].content
    latest = flow.store.read_latest("protocol")
    assert latest is not None and "How long are the inputs?" in latest[1]
    assert flow.machine.status == "awaiting_review"


# ---- failures ------------------------------------------------------------------------------------


def test_tool_error_is_returned_to_the_agent(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _run(
        flow,
        tracker,
        FakeTurn.calls(ToolCall(id="c1", name="read_protocol")),  # no protocol yet: a tool error
        FakeTurn.final(_output()),
    )
    assert outcome.ok and flow.machine.status == "awaiting_review"
    run = _events(flow, AGENT_RUN)[-1]
    assert run.data["tool_calls"] == 1 and run.data["turns"] == 2
    (tool_event,) = _events(flow, "tool.call")
    assert tool_event.by == AGENT_ID and tool_event.data["ok"] is False
    assert "no protocol yet" in tool_event.data["error"]


@pytest.mark.parametrize(
    ("turns", "stop_reason", "reason"),
    [
        ([FakeTurn.final({"review_question": "x"})], "invalid_output", "invalid_output"),
        (
            [
                FakeTurn.final(
                    _output(
                        questions=[{"text": "q", "answer_type": "category", "categories": ["a"]}]
                    )
                )
            ],
            "invalid_output",
            "invalid_output",
        ),
        ([FakeTurn.failure("HTTP 500 from the API")], "error", "HTTP 500"),
        (
            [FakeTurn.calls(ToolCall(id=f"c{n}", name="read_brief")) for n in range(3)],
            "max_turns",
            "max_turns",
        ),
        ([FakeTurn.final(_output())], "budget", "budget"),
    ],
)
def test_failures_fail_the_checkpoint(
    flow: ProjectFlow,
    tracker: CostTracker,
    turns: list[FakeTurn],
    stop_reason: str,
    reason: str,
) -> None:
    model = "fake-1"
    if stop_reason == "budget":  # a priced model and a budget smaller than one call
        tracker, model = CostTracker(flow.store, budget_usd=0.001), "gpt-4o"
    outcome = run_scoping(flow, FakeRuntime(turns, tracker, model=model), tracker, max_turns=2)
    assert not outcome.ok and outcome.stop_reason == stop_reason
    assert outcome.reason is not None and reason in outcome.reason
    assert flow.machine.status == "failed"
    fail = _events(flow, "stage.fail")[-1]
    assert fail.by == AGENT_ID and reason in fail.data["reason"]
    assert flow.store.read_latest("protocol") is None
    assert _events(flow, "stage.submit")[-1].stage == "project"  # scoping never submitted
    assert flow.store.read("chat") == []
    assert _events(flow, AGENT_RUN)[-1].data["stop_reason"] == stop_reason
    # a failed checkpoint can be drafted again
    assert _run(flow, CostTracker(flow.store, budget_usd=5.0), FakeTurn.final(_output()))[0].ok


class _Exploding:
    """Pays for one call, then raises: an adapter bug after money was spent."""

    name = "boom"

    def __init__(self, tracker: CostTracker) -> None:
        self._tracker = tracker

    def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
        self._tracker.record(
            runtime=self.name,
            model="gpt-4o",
            tokens_in=1000,
            tokens_out=100,
            stage=task.stage,
            prompt_hash="h",
        )
        raise RuntimeError("adapter bug")


def test_runtime_exception_fails_the_checkpoint(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome = run_scoping(flow, _Exploding(tracker), tracker)
    assert not outcome.ok and outcome.reason == "error: runtime raised RuntimeError: adapter bug"
    assert flow.machine.status == "failed"
    assert outcome.cost_usd == pytest.approx(tracker.spent_usd) and outcome.cost_usd > 0
    (run,) = _events(flow, AGENT_RUN)
    assert run.data["stop_reason"] == "error" and run.data["runtime"] == "boom"
    assert run.data["usage_known"] is False  # zero tokens here are unknown, not zero
    assert run.data["cost_usd"] == outcome.cost_usd


def test_wrong_checkpoint_or_status(tmp_path: Path) -> None:
    flow = ProjectFlow.create(tmp_path, "early", "Early", "scoping")  # still at `project`
    tracker = CostTracker(flow.store, budget_usd=5.0)
    with pytest.raises(TransitionError, match="not 'scoping'"):
        _run(flow, tracker, FakeTurn.final(_output()))
    flow.approve("project", by=HUMAN)
    assert _run(flow, tracker, FakeTurn.final(_output()))[0].ok
    with pytest.raises(TransitionError):  # awaiting review: a person must act first
        _run(flow, tracker, FakeTurn.final(_output()))
    assert flow.store.list_versions("protocol") == [1]


def test_resumes_a_crashed_draft(flow: ProjectFlow, tracker: CostTracker) -> None:
    flow.start_drafting("scoping", by=AGENT_ID)  # a run that died before submitting
    outcome, _ = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok and len(_events(flow, "stage.start_drafting")) == 2  # project + scoping


# ---- approval adopts the protocol ----------------------------------------------------------------


def test_approval_adopts_the_protocol(flow: ProjectFlow, tracker: CostTracker) -> None:
    _run(flow, tracker, FakeTurn.final(_output()))
    assert flow.store.meta.protocol_version == 0
    brief_version = flow.approve("scoping", by=HUMAN)
    assert flow.store.meta.protocol_version == 1
    assert flow.machine.current_checkpoint == "gather.upload"
    (adopted,) = _events(flow, PROTOCOL_ADOPTED)
    assert adopted.data == {"version": 1} and adopted.by == HUMAN
    latest = flow.store.read_latest("brief")
    assert latest is not None and latest[0] == brief_version
    body = section(latest[1], "Review question")
    assert body is not None
    assert body.startswith("How are LLMs evaluated on long-document reasoning? (protocol v1)")
    assert "Research questions:\n- RQ1 Which benchmarks are used, and are they open?" in body
    assert "- Q2 (extract, yes_no; serves RQ1) Is the benchmark released?" in body
    assert (
        "- I1 Evaluates an LLM" in body and "- E1 Written in a language other than English" in body
    )
    assert "Recommended review type: scoping" in body
    log = section(latest[1], "Stage log")
    assert log is not None and "scoping approved by dana (protocol v1)" in log


def test_approval_needs_a_readable_protocol(flow: ProjectFlow) -> None:
    flow.start_drafting("scoping", by=AGENT_ID)
    flow.submit("scoping", by=AGENT_ID)  # submitted with no protocol written
    events = len(flow.store.read("events"))
    with pytest.raises(TransitionError, match="no protocol"):
        flow.approve("scoping", by=HUMAN)
    flow.store.write_version("protocol", "review_question: x\nquestions: []\n")
    with pytest.raises(TransitionError, match="protocol v1 cannot be approved"):
        flow.approve("scoping", by=HUMAN)
    assert len(flow.store.read("events")) == events
    assert flow.machine.status == "awaiting_review" and flow.store.meta.protocol_version == 0


def test_completed_output_the_protocol_refuses(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schema and the model agree today; if they ever drift, the stage still fails cleanly."""

    def refuse(output: Any) -> Any:
        raise ProtocolError("invalid scoping output: drifted")

    monkeypatch.setattr("literate.stages.scoping.protocol_from_output", refuse)
    outcome, _ = _run(flow, tracker, FakeTurn.final(_output()))
    assert not outcome.ok and outcome.stop_reason == "invalid_output"
    assert outcome.reason == "invalid_output: invalid scoping output: drifted"
    assert flow.machine.status == "failed" and flow.store.read_latest("protocol") is None
    # the runtime itself completed; its record says so
    assert _events(flow, AGENT_RUN)[-1].data["stop_reason"] == "completed"


def test_failed_adoption_is_recorded(
    flow: ProjectFlow, tracker: CostTracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(flow, tracker, FakeTurn.final(_output()))

    real = flow.store.update_meta

    def broken(**changes: Any) -> Any:
        if "protocol_version" in changes:  # the machine's own writes still work
            raise OSError("disk full")
        return real(**changes)

    monkeypatch.setattr(flow.store, "update_meta", broken)
    flow.approve("scoping", by=HUMAN)
    assert flow.machine.current_checkpoint == "gather.upload"  # the approval stands
    (failed,) = _events(flow, PROTOCOL_FAILED)
    assert failed.data == {"version": 1, "error": "OSError: disk full"}
    assert _events(flow, PROTOCOL_ADOPTED) == []
    latest = flow.store.read_latest("brief")
    assert latest is not None and section(latest[1], "Review question") == EMPTY_QUESTION


def test_adoption_stands_when_only_its_event_fails(
    flow: ProjectFlow,
    tracker: CostTracker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _run(flow, tracker, FakeTurn.final(_output()))
    real = flow.store.append

    def broken(log: Any, record: Any) -> None:
        if getattr(record, "kind", None) == PROTOCOL_ADOPTED:
            raise OSError("disk full")
        real(log, record)

    monkeypatch.setattr(flow.store, "append", broken)
    flow.approve("scoping", by=HUMAN)
    assert flow.store.meta.protocol_version == 1  # project.yaml holds the adoption
    assert _events(flow, PROTOCOL_FAILED) == [] and _events(flow, PROTOCOL_ADOPTED) == []
    assert "protocol v1 adopted but its event was not recorded" in caplog.text
    latest = flow.store.read_latest("brief")
    assert latest is not None
    body = section(latest[1], "Review question")
    assert body is not None and "(protocol v1)" in body  # the brief agrees with project.yaml


# ---- placeholders (H6-5) -------------------------------------------------------------------------


def _criteria_problem(inclusion: list[str]) -> str | None:
    from literate.core.protocol import SCOPING_OUTPUT_SCHEMA, scoping_output_rules
    from literate.runtime.base import check_submission

    output = _output(inclusion=inclusion)
    return check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules())


@pytest.mark.parametrize(
    "criterion",
    [
        "Papers published after a specific year (to be defined).",
        "Studies after a year to be determined",
        "Published after a date to be decided",
        "Region to be confirmed",
        "Sample size to be specified",
        "Published after TBD",
        "Language TBC",
        "Written in a specific language",
        "Published after YYYY",
        "Published after [year]",
        "Written in <language>",
    ],
)
def test_a_placeholder_criterion_is_refused(criterion: str) -> None:
    problem = _criteria_problem(["Evaluates an LLM", criterion])
    assert problem is not None
    assert "inclusion/1" in problem and "must not match" in problem
    assert criterion[:20] in problem


@pytest.mark.parametrize(
    "criterion",
    [
        "Published in 2020 or later",
        "Specific to large language models",
        "Studies in English",
        "Defined benchmarks for long documents",
        "Reports results on at least 3 datasets",
        "Uses a domain-specific language",
        "Task-specific time series forecasting",
        "Participants aged < 18 or samples > 100",
    ],
)
def test_ordinary_criteria_pass(criterion: str) -> None:
    assert _criteria_problem([criterion]) is None


def test_a_placeholder_gets_a_correction_and_the_fix_is_written(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    seen: list[str] = []

    def script(messages: list[Message]) -> FakeTurn:
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if not rejected:
            return FakeTurn.final(
                _output(inclusion=["Published after a specific year (to be defined)"])
            )
        seen.append(str(rejected[0].error))
        return FakeTurn.final(_output(inclusion=["Published in 2020 or later"]))

    runtime = FakeRuntime(script, tracker)
    outcome = run_scoping(flow, runtime, tracker)
    assert outcome.ok
    (feedback,) = seen  # the model saw the rejection before its second submission
    assert "inclusion/0" in feedback and "must not match" in feedback
    protocol = protocol_from_yaml(flow.store.read_version("protocol", outcome.protocol_version))
    assert [c.text for c in protocol.inclusion] == ["Published in 2020 or later"]
    (task,) = runtime.tasks
    assert task.output_rules is not None
    assert "leave it out and ask for the value in clarifying_questions" in task.system


def test_the_draft_reads_the_persons_documents(flow: ProjectFlow, tracker: CostTracker) -> None:
    add_attachment(flow.store, "proposal.md", b"We study tutoring chatbots in schools.", by="dana")
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok
    first = runtime.tasks[0].messages[0].content
    assert "The person's own documents:\n\n## proposal.md\nWe study tutoring chatbots" in first


def test_the_draft_and_a_revision_follow_the_method(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    method = "# Method\n" + method_for("scoping", "drafting")
    _, runtime = _run(flow, tracker, FakeTurn.final(_output()))
    assert method in runtime.tasks[0].system
    revision = FakeRuntime([FakeTurn.final(_output())], tracker)
    outcome = revise_scoping(flow, revision, tracker, "Only 2020 onwards.", HUMAN)
    assert outcome.ok and method in revision.tasks[0].system
    assert "## Framework: PCC" in revision.tasks[0].system


def test_the_draft_maps_questions_to_research_questions(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    gap = {"text": "Which document types are never tested?", "answer_type": "text"}
    output = _output(
        research_questions=["Which benchmarks are used?", "What is missing?"],
        questions=[
            {"text": "Which benchmark is used?", "answer_type": "text", **EXTRACT},
            {**gap, "kind": "gap", "serves": ["RQ2"]},
        ],
    )
    outcome, runtime = _run(flow, tracker, FakeTurn.final(output))
    assert outcome.ok
    system = runtime.tasks[0].system
    assert "research_questions:" in system and '"gap"' in system and "serves" in system
    assert 'An "extract" question' in system  # the drafting guide says how to choose
    protocol = protocol_from_yaml(flow.store.read_latest("protocol")[1])  # type: ignore[index]
    assert [r.id for r in protocol.research_questions] == ["RQ1", "RQ2"]
    assert [(q.id, q.kind, q.serves) for q in protocol.questions] == [
        ("Q1", "extract", ("RQ1",)),
        ("Q2", "gap", ("RQ2",)),
    ]


# ---- exclusions as positive conditions; outcomes in a systematic review (H8-12) ----------------


def _exclusion_problem(exclusion: list[str], **rules: bool) -> str | None:
    from literate.core.protocol import SCOPING_OUTPUT_SCHEMA, scoping_output_rules
    from literate.runtime.base import check_submission

    output = _output(exclusion=exclusion)
    return check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules(**rules))


@pytest.mark.parametrize(
    "criterion",
    [
        "Studies not addressing large language models",
        "Studies that do not focus on defences",
        "Papers that don't report results",
        "Non-empirical studies",
        "Nonrandomised studies",
        "Studies without a comparison",
        "No empirical evaluation",
        "Lacking a comparison",
        "Papers that don\u2019t report results",
    ],
)
def test_a_negated_exclusion_is_refused(criterion: str) -> None:
    problem = _exclusion_problem(["Published before 2015", criterion])
    assert problem is not None and "exclusion/1" in problem
    assert "an exclusion criterion is worded in the negative" in problem


@pytest.mark.parametrize(
    "criterion",
    [
        "Studies of systems other than large language models",
        "Opinion pieces, editorials and narrative reviews",
        "Published before 2015",
        "Written in a language other than English",
        "Announcements and notices",
    ],
)
def test_a_positive_exclusion_passes(criterion: str) -> None:
    assert _exclusion_problem([criterion]) is None


def test_inclusion_criteria_may_be_negated() -> None:
    from literate.core.protocol import SCOPING_OUTPUT_SCHEMA, scoping_output_rules
    from literate.runtime.base import check_submission

    output = _output(inclusion=["Not limited to one language"])
    assert check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules()) is None


def test_a_negated_suggested_exclusion_is_refused() -> None:
    from literate.core.protocol import SCOPING_OUTPUT_SCHEMA, scoping_output_rules
    from literate.runtime.base import check_submission

    output = _output(suggestions={"exclusion": ["Non-English papers"]})
    problem = check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules())
    assert problem is not None and "worded in the negative" in problem


def test_every_negated_exclusion_is_told_in_one_correction() -> None:
    """#559: three negated criteria took three corrections, one each, and the run had two."""
    problem = _exclusion_problem(
        ["Non-empirical studies", "Published before 2015", "Studies not about LLMs"]
    )
    assert problem is not None
    first = problem.split(" (the same holds at ")[0]
    assert "worded in the negative" in first and (
        "'Non-empirical studies'" in first or "'Studies not about LLMs'" in first
    )
    assert "exclusion/0" in problem and "exclusion/2" in problem and "exclusion/1" not in problem
    assert "correct them all at once" in problem


def test_a_draft_with_three_negated_exclusions_is_corrected_in_one_turn(
    flow: ProjectFlow, tracker: CostTracker
) -> None:
    """#559, on the fake runtime: a model that rewrites only the criteria a rejection names, as
    the live one did, used up its two corrections on three negated criteria and scoping failed."""
    import re

    negated = ["Non-empirical studies", "Studies not about LLMs", "Papers without results"]
    drafts: list[list[str]] = []

    def script(messages: list[Message]) -> FakeTurn:
        exclusion = list(drafts[-1]) if drafts else list(negated)
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if rejected:
            for n in re.findall(r"exclusion/(\d+)", str(rejected[-1].error)):
                exclusion[int(n)] = f"Positive condition {n}"
        drafts.append(exclusion)
        return FakeTurn.final(_output(exclusion=exclusion))

    outcome = run_scoping(flow, FakeRuntime(script, tracker), tracker)
    assert outcome.ok, outcome.reason
    assert len(drafts) == 2  # the first draft and one corrected draft
    protocol = protocol_from_yaml(flow.store.read_version("protocol", outcome.protocol_version))
    assert [c.text for c in protocol.exclusion] == [f"Positive condition {n}" for n in range(3)]


def test_one_negated_exclusion_lists_no_others() -> None:
    problem = _exclusion_problem(["Published before 2015", "Non-empirical studies"])
    assert problem is not None and "the same holds" not in problem


def test_a_gap_question_may_leave_its_answer_type_out() -> None:
    """#559: a gap question is always text; a draft that left the type out failed scoping."""
    from literate.core.protocol import (
        SCOPING_OUTPUT_SCHEMA,
        protocol_from_output,
        scoping_output_rules,
    )
    from literate.runtime.base import check_submission

    gap = {"text": "What is understudied?", "kind": "gap", "serves": ["RQ1"]}
    output = _output(questions=[*_output()["questions"], gap])
    assert check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules()) is None
    assert protocol_from_output(output).questions[-1].answer_type == "text"


@pytest.mark.parametrize(
    ("suggestion", "told"),
    [
        ({"categories": ["a", "b"], "kind": "extract"}, "'kind' was unexpected"),
        ({"categories": ["a"]}, "has 1 items, needs at least 2"),
        ({}, "'categories' is a required property"),
    ],
)
def test_a_suggested_category_question_is_told_what_is_wrong(
    suggestion: dict[str, Any], told: str
) -> None:
    """#559: each of these was told "'category' is not one of ['text', 'yes_no', 'number']",
    which named a value the agent may use and left it nothing to correct."""
    from literate.core.protocol import SCOPING_OUTPUT_SCHEMA, scoping_output_rules
    from literate.runtime.base import check_submission

    question = {"text": "Which setting?", "answer_type": "category", **suggestion}
    output = _output(suggestions={"questions": [question]})
    problem = check_submission(output, SCOPING_OUTPUT_SCHEMA, scoping_output_rules())
    assert problem is not None and told in problem and "is not one of" not in problem


OUTCOMES = [
    {"name": "Attack success rate", "description": "Share of attacks that succeed."},
    {"name": "Utility cost"},
]


def _systematic(tmp_path: Path) -> ProjectFlow:
    flow = ProjectFlow.create(tmp_path, "sys", "Systematic review", "systematic")
    flow.approve("project", by=HUMAN)
    return flow


def test_a_systematic_draft_without_outcomes_gets_a_correction_turn(tmp_path: Path) -> None:
    flow = _systematic(tmp_path)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    seen: list[str] = []

    def script(messages: list[Message]) -> FakeTurn:
        rejected = [m.tool_result for m in messages if m.tool_result and m.tool_result.error]
        if not rejected:
            return FakeTurn.final(_output(outcomes=[]))
        seen.append(str(rejected[0].error))
        return FakeTurn.final(_output(outcomes=OUTCOMES))

    runtime = FakeRuntime(script, tracker)
    outcome = run_scoping(flow, runtime, tracker)
    assert outcome.ok
    (feedback,) = seen
    assert "outcomes" in feedback and "needs at least 1" in feedback
    latest = flow.store.read_latest("protocol")
    assert latest is not None
    protocol = protocol_from_yaml(latest[1])
    assert [(o.id, o.name) for o in protocol.outcomes] == [
        ("O1", "Attack success rate"),
        ("O2", "Utility cost"),
    ]
    assert protocol.outcomes[0].description == "Share of attacks that succeed."
    (task,) = runtime.tasks
    assert "outcomes: the outcomes or findings the review reports and rates" in task.system
    assert "Never leave outcomes empty." in task.system


def test_a_systematic_draft_that_omits_outcomes_gets_a_correction_turn(tmp_path: Path) -> None:
    flow = _systematic(tmp_path)
    tracker = CostTracker(flow.store, budget_usd=5.0)
    runtime = FakeRuntime(
        [FakeTurn.final(_output()), FakeTurn.final(_output(outcomes=OUTCOMES))], tracker
    )
    assert run_scoping(flow, runtime, tracker).ok
    (run,) = _events(flow, AGENT_RUN)
    assert run.data["turns"] == 2 and run.data["tool_calls"] == 1  # the rejected submission


def test_a_scoping_review_needs_no_outcomes(flow: ProjectFlow, tracker: CostTracker) -> None:
    outcome, runtime = _run(flow, tracker, FakeTurn.final(_output()))
    assert outcome.ok
    (run,) = _events(flow, AGENT_RUN)
    assert run.data["turns"] == 1
    (task,) = runtime.tasks
    assert "outcomes" not in task.system.split("# Method")[0]
