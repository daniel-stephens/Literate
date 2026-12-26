"""Runtime contract records and helpers (issue #8, H0-4)."""

import json

import jsonschema
import pytest
from pydantic import ValidationError

from literate.runtime.base import (
    AgentResult,
    AgentRuntime,
    AgentTask,
    Message,
    ToolCall,
    ToolExecutor,
    ToolResult,
    ToolSpec,
    TraceEntry,
    Usage,
    estimate_tokens,
    prompt_hash,
    task_text,
    validate_output,
)

SCHEMA = {
    "type": "object",
    "properties": {"questions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
    "required": ["questions"],
    "additionalProperties": False,
}


def _task(**overrides: object) -> AgentTask:
    base: dict[str, object] = {
        "system": "You draft scoping questions.",
        "messages": [Message(role="user", content="Draft three questions.")],
        "tools": [ToolSpec(name="read_brief", description="Read the brief")],
        "output_schema": SCHEMA,
        "model": "fake-1",
        "max_turns": 4,
        "budget_remaining_usd": 1.0,
        "stage": "scoping",
        "protocol_version": 1,
    }
    return AgentTask.model_validate({**base, **overrides})


def test_task_and_result_roundtrip() -> None:
    task = _task()
    assert AgentTask.model_validate_json(task.model_dump_json()) == task
    call = ToolCall(id="c1", name="read_brief", arguments={"version": 1})
    result = AgentResult(
        output={"questions": ["q1"]},
        trace=[
            TraceEntry(
                turn=1,
                call=call,
                result=ToolResult(call_id="c1", name="read_brief", output="brief text"),
            )
        ],
        usage=Usage(tokens_in=10, tokens_out=5, calls=2),
        cost_usd=0.001,
        model="fake-1",
        runtime="fake",
        stop_reason="completed",
    )
    assert AgentResult.model_validate_json(result.model_dump_json()) == result
    assert result.ok
    assert not result.model_copy(update={"stop_reason": "budget"}).ok
    assert json.loads(result.model_dump_json())["trace"][0]["call"]["arguments"] == {"version": 1}
    # unknown fields and bad values are rejected
    with pytest.raises(ValidationError):
        AgentTask.model_validate({**task.model_dump(), "temperature": 0.2})
    with pytest.raises(ValidationError):
        _task(max_turns=0)
    with pytest.raises(ValidationError):
        _task(budget_remaining_usd=-1)
    with pytest.raises(ValidationError):
        AgentResult(model="m", runtime="fake", stop_reason="gave_up")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Message(role="model", content="x")  # type: ignore[arg-type]
    assert ToolSpec(name="t", description="d").parameters == {"type": "object", "properties": {}}


def test_prompt_hash_is_stable() -> None:
    task = _task()
    assert prompt_hash(task) == prompt_hash(_task())
    assert len(prompt_hash(task)) == 64
    changed = _task(messages=[Message(role="user", content="Draft four questions.")])
    assert prompt_hash(changed) != prompt_hash(task)
    assert prompt_hash(_task(system="other")) != prompt_hash(task)
    assert prompt_hash(_task(tools=[])) != prompt_hash(task)
    assert prompt_hash(_task(output_schema=None)) != prompt_hash(task)
    # limits and hints are not part of what the model saw
    assert prompt_hash(_task(max_turns=9, budget_remaining_usd=5.0, model="x")) == prompt_hash(task)


def test_validate_output() -> None:
    assert validate_output({"questions": ["q1"]}, SCHEMA) is None
    assert validate_output("anything", None) is None
    problem = validate_output({"questions": []}, SCHEMA)
    assert problem is not None and "questions" in problem and "schema" in problem
    problem = validate_output({"questions": ["q"], "extra": 1}, SCHEMA)
    assert problem is not None and "<root>" in problem
    problem = validate_output("not an object", SCHEMA)
    assert problem is not None
    problem = validate_output({}, {"type": "nonsense"})
    assert problem is not None and "schema itself is invalid" in problem


def test_token_estimate_and_task_text() -> None:
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * 400) == 100
    text = task_text(_task())
    assert "You draft scoping questions." in text
    assert "Draft three questions." in text
    assert "read_brief" in text
    # the conversation so far, tool calls and tool results included, grows the estimate
    call = ToolCall(id="c1", name="read_brief", arguments={"version": 1})
    grown = [
        *_task().messages,
        Message(role="assistant", tool_calls=[call]),
        Message(
            role="tool", tool_result=ToolResult(call_id="c1", name="read_brief", output="x" * 4000)
        ),
    ]
    longer = task_text(_task(), grown)
    assert '"version": 1' in longer
    assert "x" * 4000 in longer
    assert estimate_tokens(longer) > estimate_tokens(text) + 900


def test_protocols_are_runtime_checkable() -> None:
    class Executor:
        def call(self, call: ToolCall) -> ToolResult:
            return ToolResult(call_id=call.id, name=call.name, output="ok")

    class Runtime:
        name = "x"

        def run(self, task: AgentTask, tools: ToolExecutor) -> AgentResult:
            return AgentResult(model="m", runtime="x", stop_reason="completed")

    assert isinstance(Executor(), ToolExecutor)
    assert isinstance(Runtime(), AgentRuntime)
    assert not isinstance(object(), ToolExecutor)


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (
            "Incorrect API key provided: ssk-proj****************WXYZ. See",
            "Incorrect API key provided: sk-***. See",
        ),
        ("key sk-ant-api03-AbC_dEf-123 failed", "key sk-*** failed"),
        ("plain sk-1234567890abcdef", "plain sk-***"),
        ("task-123 and risk-free stay", "task-123 and risk-free stay"),
    ],
)
def test_redact_secrets(text: str, kept: str) -> None:
    from literate.runtime.base import redact_secrets

    assert redact_secrets(text) == kept


def test_a_pattern_rule_with_a_comment_is_told_in_words_not_as_a_regex() -> None:
    # #424: the model is told what is asked, not shown the regular expression
    plain = {"properties": {"confirm": {"pattern": "[^?]$"}}}
    problem = validate_output({"confirm": "Is it?"}, plain)
    assert problem is not None and "'Is it?' does not match '[^?]$'" in problem
    said = {"properties": {"confirm": {"pattern": "[^?]$", "$comment": "ask nothing here"}}}
    problem = validate_output({"confirm": "Is it?"}, said)
    assert problem is not None and problem.endswith(
        "confirm: 'Is it?' is not allowed: ask nothing here"
    )
    assert "[^?]" not in problem
    assert validate_output({"confirm": "Noted."}, said) is None


def test_schema_breach_reads_back_what_validate_output_wrote() -> None:
    # #448: one place for the wording, so a stage's plain sentence cannot drift from it
    from literate.runtime.base import schema_breach

    problem = validate_output({"questions": []}, SCHEMA)
    assert problem is not None
    breach = schema_breach(problem)
    assert breach is not None and breach[0] == "questions"
    assert problem == f"output does not match the schema at {breach[0]}: {breach[1]}"
    assert schema_breach("the API is down") is None
    assert schema_breach("the output schema itself is invalid: x") is None


ACTION = {"kind": "run", "checkpoint": "scoping"}


@pytest.mark.parametrize(
    ("action", "status", "told"),
    [
        # #559 review: an object action must not be told it should be null
        ({**ACTION, "checkpoint": "gather"}, "not_started", "'gather' is not one of ['scoping']"),
        ({**ACTION, "checkpoint": "gather"}, "awaiting_review", "'gather' is not one of"),
        ({"kind": "send_back", "checkpoint": "scoping"}, "awaiting_review", "'note' is a required"),
        ({**ACTION, "request": "a" * 1001}, "not_started", "needs at most 1000"),
    ],
)
def test_an_any_of_breach_tells_the_branch_the_value_meant(
    action: dict[str, str], status: str, told: str
) -> None:
    from literate.stages.chat import MAX_ACTION_TEXT, chat_output_schema

    assert MAX_ACTION_TEXT == 1000
    problem = validate_output(
        {"reply": "ok", "action": action}, chat_output_schema("scoping", status)
    )
    assert problem is not None and told in problem and "of type 'null'" not in problem


def test_a_tie_between_branches_keeps_jsonschemas_own_choice() -> None:
    """Two branches the value fits, each with one error: neither is told over the other."""
    schema = {
        "anyOf": [
            {"type": "object", "required": ["a"]},
            {"type": "object", "required": ["b"]},
        ]
    }
    expected = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(schema).iter_errors({})
    )
    assert expected is not None
    problem = validate_output({}, schema)
    assert problem is not None and problem.endswith(expected.message)


def test_a_value_that_fits_no_branch_keeps_jsonschemas_own_choice() -> None:
    schema = {"anyOf": [{"enum": ["x"]}, {"type": "null"}]}
    problem = validate_output("y", schema)
    assert problem is not None and problem.endswith(
        "'y' is not valid under any of the given schemas"
    )


def test_every_breach_of_one_commented_not_rule_is_listed() -> None:
    rule = {"not": {"pattern": "^no", "$comment": "say what it is"}}
    schema = {"type": "array", "items": rule}
    problem = validate_output(["no a", "yes", "no b"], schema)
    assert problem is not None and "'no " in problem and "say what it is" in problem
    assert "(the same holds at " in problem and "correct them all at once" in problem
    assert validate_output(["yes", "no b"], schema) is not None
    assert "the same holds" not in str(validate_output(["yes", "no b"], schema))
