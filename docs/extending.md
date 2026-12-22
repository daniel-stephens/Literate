# Extending the harness

How to add a stage, a tool, a runtime or a review type. Every name below is real code; `tests/test_docs.py`
fails if one of them stops existing. Read `docs/SPEC.md` §2 first: a change that breaks a design rule
is a blocker in review.

The rules every extension keeps:
- **Only approval advances.** Agents draft and submit; `literate.core.machine.StageMachine` is the only
  thing that moves a checkpoint, and only `approve` by a person (or `auto` in the eval) moves it forward.
- **Every claim traces to a source.** Decisions carry a criterion and reason; answers carry a quote and
  page, checked by `literate.core.quotes.check_quote`.
- **Runtime-neutral stages.** Stage code never imports a vendor SDK. Only `src/literate/runtime/` does
  (a test in `tests/core/test_store.py` enforces it).
- **One writer.** Only `literate.core.store.ProjectStore` writes a project folder.
- **Never a fake success.** A failure is recorded with its reason and the checkpoint fails or stays
  drafting.

## Add a stage (a checkpoint with an agent)

1. **Place it.** Add the checkpoint to `literate.core.stages.CHECKPOINTS` in pipeline order, and give it a
   tool allowlist in `literate.tools.allowlists.ALLOWLISTS` (only the tools its agent needs: rule 4).
2. **The draft.** Define the agent's output as a JSON schema and a checker in `src/literate/core/`
   (for example `literate.core.screening.SCREENING_OUTPUT_SCHEMA` and
   `literate.core.screening.checklist_from_output`). Code, not the model, assigns ids, counts and derived
   values.
3. **The run.** Write `src/literate/stages/<stage>.py` with a `run_<stage>(flow, runtime, tracker, …)`
   that refuses the wrong checkpoint or status, builds the task with `literate.stages.base.build_task`
   (the brief and the send-back notes go into the system prompt), runs it with
   `literate.stages.base.run_agent`, records it with `literate.stages.base.record_agent_run`, checks the
   output, writes the draft through the store and submits, or fails the checkpoint with the reason.
   Put untrusted text (paper text, metadata) inside data tags through `literate.stages.base.data_text`.
4. **The gate.** If approving needs more than the machine's check (a merge, a calibration, human checks),
   add a `_check_<stage>` refusal and any after-approval work to `literate.core.flow.ProjectFlow.approve`.
   A refusal writes nothing; work after the approval records its failure and never undoes the approval.
5. **The interfaces.** Show the draft in `literate.core.views.checkpoint_view` (the CLI and the API share
   it), add the run to `literate.cli.cmd_run`, and add the checkpoint to `literate.api.projects.RUNNABLE`.
6. **Tests** with `literate.runtime.fake.FakeRuntime`: happy path, send-back (notes reach the agent),
   tool error, schema-invalid output, runtime error, budget exceeded (SPEC §5), and every refusal writing
   nothing.

## Add a tool

1. Write a function `(context, arguments) -> dict` and register a `literate.tools.registry.Tool` (name,
   description, JSON schema of the arguments, function) in a `register_…` function, then call it from
   `literate.tools.default_registry`. Bound every numeric argument in the schema; the registry validates
   arguments before the function runs.
2. Add the name to the allowlists of the checkpoints that may use it. Names in
   `literate.tools.registry.RESERVED_NAMES` (approve, send_back, submit_output) can never be registered.
3. The function gets a `literate.tools.registry.ToolContext` (store, checkpoint, protocol version, who
   is calling). It raises `literate.tools.registry.ToolError` for a refusal the agent should see; every
   call leaves a `tool.call` event with argument keys and sizes, never the values.
4. Tests: the schema, a good call, each refusal, and that the tool appears only in its allowlists.

## Add a runtime

1. Implement the `literate.runtime.base.AgentRuntime` protocol in `src/literate/runtime/<name>_adapter.py`:
   `run(task, tools)` takes a `literate.runtime.base.AgentTask` and returns a
   `literate.runtime.base.AgentResult`. Run the tool-use loop yourself, call tools through the executor,
   and return the final output through the synthetic `submit_output` tool.
2. Charge every call through the `literate.runtime.cost.CostTracker` before it is made, and add the model's
   prices to `literate.runtime.cost.DEFAULT_PRICES` (an unknown model is priced at a conservative
   fallback, never at zero). Retry rate limits and 5xx with backoff.
3. Pass every exception message through `literate.runtime.base.redact_secrets` before it reaches an
   error.
4. Register the name in `literate.runtime.select.make_runtime` and `literate.runtime.select.RUNTIME_NAMES`,
   importing the vendor SDK lazily there.
5. Tests with recorded responses (no network): a full loop, tool errors fed back, invalid output, max
   turns, budget, retries, usage and cost.

## Add a review type

1. Add a `literate.core.review_types.ReviewSettings` bundle to `literate.core.review_types.BUNDLES`:
   reviewers, whether the agent may exclude alone, `human_checks` (see
   `literate.core.review_types.HumanChecks`), quality scoring, required fields, the reporting checklist
   and the calibration size.
2. Stages read the bundle, never the review type's name: `literate.core.calibration.checks_due` and
   `literate.core.answers.answer_checks_due` decide what a person must check. A feature only one type
   needs goes behind a bundle field.
3. Tests: the bundle validates, and the checks it implies (`tests/stages/test_filter_gates.py` shows the
   pattern for each `human_checks` mode).
