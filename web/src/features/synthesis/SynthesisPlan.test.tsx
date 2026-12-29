// The synthesis plan and certainty panels of a systematic review's Synthesis page (H8-6b, #386).
import { CanWrite, OWN_MODEL_NEEDED, RunHeld } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CertaintyRow, ProjectStatus, SynthesisPlan, SynthesisPlanView } from "../../api";
import SynthesisPage from "./SynthesisPage";

const STATUS: ProjectStatus = {
  slug: "demo",
  name: "Demo review",
  review_type: "systematic",
  settings_bundle: "systematic",
  protocol_version: 1,
  checkpoint: "synthesis",
  status: "not_started",
  done: false,
  papers: 2,
  decisions: 2,
  answers: 4,
  spent_usd: 0,
  send_back_notes: [],
};

const PLAN: SynthesisPlan = {
  groups: [
    {
      id: "G1",
      name: "Pair programming",
      rationale: "Same intervention.",
      outcome_ids: ["O1", "O2"],
      metric: "Defects per KLOC; hours.",
      method: "vote_counting_direction_of_effect",
      method_reason: "effects are reported in different units",
    },
  ],
  heterogeneity: "By team experience.",
  sensitivity: "Without studies at serious risk of bias.",
  reporting_bias: "Missing outcomes noted per study.",
  outcomes: [],
};
const OUTCOMES = [
  { id: "O1", name: "Defects" },
  { id: "O2", name: "Effort" },
];
const BLOCKED = "approve a synthesis plan before synthesis is drafted";

function domain(rating: CertaintyRow["domains"]["consistency"]["rating"], reason: string, ids: string[] = []) {
  return { rating, reason, appraisal_ids: ids };
}

function row(id: string, changes: Partial<CertaintyRow> = {}): CertaintyRow {
  return {
    outcome_id: id,
    finding: `Finding for ${id}.`,
    study_ids: ["p-long", "p-two"],
    domains: {
      risk_of_bias: domain("serious", "p-two scored low on quality.", ["ap-7"]),
      consistency: domain("no_serious", "p-long and p-two agree."),
      directness: domain("no_serious", "Same population."),
      imprecision: domain("no_serious", "Enough data."),
      reporting_bias: domain("no_serious", "No sign of it."),
    },
    start: "low",
    start_reason: "p-two is a case study, not randomized.",
    default: "very_low",
    override: null,
    ...changes,
  };
}

function view(changes: Partial<SynthesisPlanView> = {}): SynthesisPlanView {
  return { quality_scoring: true, outcomes: OUTCOMES, blocked: BLOCKED, latest: null, approved: null, certainty: null, ...changes };
}

const APPROVED = { version: 1, plan: PLAN, by: "dana", time: "2026-12-13T10:00:00Z", after_extraction: true };

type Call = { method: string; path: string; body: unknown };

/** A fake API serving ``state``; ``refuse`` answers a POST/PUT path with a 422 and that reason. */
function server(state: { view: SynthesisPlanView; papers?: { id: string; title: string }[] }, refuse: Record<string, string> = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(init.body as string) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method !== "GET" && refuse[path]) return json({ detail: refuse[path] }, 422);
      if (path === "/projects/demo/checkpoints/synthesis") return json({ slug: "demo", checkpoint: "synthesis", version: null });
      if (path === "/projects/demo/synthesis-plan" && method === "GET") return json(state.view);
      if (path === "/projects/demo/synthesis-plan" && method === "PUT") return json({ version: 2 });
      if (path.endsWith("/run")) return json({ job_id: "job-1" }, 202);
      if (path === "/projects/demo/jobs/job-1") return json({ job_id: "job-1", state: "done", result: { ok: true } });
      if (path === "/projects/demo/synthesis-plan/approve") return json({ approved: {} });
      if (path === "/projects/demo/certainty/override") return json({ version: 2 });
      if (path === "/projects/demo/papers" && state.papers) return json({ papers: state.papers });
      if (path === "/projects/demo/reporting") return json({ registration: null, funding: null, competing_interests: null });
      return json({ detail: `unexpected ${method} ${path}` }, 404);
    }),
  );
  return calls;
}

function Page({ person = "dana", status = STATUS }: { person?: string; status?: ProjectStatus }) {
  const [revision, setRevision] = useState(0);
  return <SynthesisPage slug="demo" person={person} status={status} revision={revision} onChanged={() => setRevision((n) => n + 1)} />;
}

const tab = async (name: RegExp) => userEvent.click(await screen.findByRole("tab", { name }));
const plan = () => screen.findByRole("region", { name: "Synthesis plan" });
const sent = (calls: Call[], method: string, path: string) => calls.filter((c) => c.method === method && c.path === path);

afterEach(() => vi.unstubAllGlobals());

describe("Synthesis plan (systematic)", () => {
  it("explains why the report is disabled, and drafts the plan with the agent", async () => {
    const state = { view: view() };
    const calls = server(state);
    render(<Page />);
    // no report yet and the plan holds it back: the page opens on the plan
    expect(within(await plan()).getByText(/No plan yet/)).toBeInTheDocument();
    await tab(/^Report$/);
    expect(await screen.findByTestId("synthesis-blocked")).toHaveTextContent(`The report waits for the synthesis plan: ${BLOCKED}`);
    expect(await screen.findByRole("button", { name: "Write the report" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Go to the plan" }));
    expect(screen.getByRole("tab", { name: "Plan · to draft" })).toHaveFocus();
    state.view = view({ latest: { version: 1, plan: PLAN } });
    await userEvent.click(screen.getByRole("button", { name: "Draft the plan with the agent" }));
    expect(sent(calls, "POST", "/projects/demo/synthesis-plan/run")).toHaveLength(1);
    expect(await screen.findByText("Plan v1, not approved yet.", {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("shows every part of the plan, with proposed outcomes when the protocol has none", async () => {
    const proposed = { ...PLAN, outcomes: OUTCOMES };
    server({ view: view({ outcomes: [], latest: { version: 1, plan: proposed } }) });
    render(<Page />);
    const panel = await plan();
    expect(await within(panel).findByRole("heading", { name: "G1: Pair programming" })).toBeInTheDocument();
    for (const text of [
      "Same intervention.",
      "Defects, Effort",
      "Defects per KLOC; hours.",
      "Vote counting based on direction of effect: effects are reported in different units",
      "By team experience.",
      "Without studies at serious risk of bias.",
      "Missing outcomes noted per study.",
      "O1: Defects",
    ])
      expect(within(panel).getByText(text)).toBeInTheDocument();
    expect(within(panel).getByRole("heading", { name: "Proposed outcomes (the protocol names none)" })).toBeInTheDocument();
  });

  it("saves a person's edit as the next version", async () => {
    const calls = server({ view: view({ latest: { version: 1, plan: PLAN } }) });
    render(<Page />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit the plan" }));
    const sensitivity = screen.getByLabelText("Sensitivity checks");
    await userEvent.clear(sensitivity);
    await userEvent.type(sensitivity, "None planned.");
    await userEvent.click(screen.getByLabelText("O2: Effort"));
    await userEvent.selectOptions(screen.getByLabelText("G1 method"), "narrative");
    await userEvent.click(screen.getByRole("button", { name: "Save as plan v2" }));
    await waitFor(() => expect(sent(calls, "PUT", "/projects/demo/synthesis-plan")).toHaveLength(1));
    const body = sent(calls, "PUT", "/projects/demo/synthesis-plan")[0].body as { by: string; plan: SynthesisPlan };
    expect(body.by).toBe("dana");
    expect(body.plan.sensitivity).toBe("None planned.");
    expect(body.plan.groups[0].outcome_ids).toEqual(["O1"]);
    expect(body.plan.groups[0].method).toBe("narrative");
    expect(screen.queryByRole("form", { name: "Edit the plan" })).not.toBeInTheDocument();
  });

  it("shows the API's reason when a plan is refused", async () => {
    const reason = "outcomes in no group: ['O2']";
    server({ view: view({ latest: { version: 1, plan: PLAN } }) }, { "/projects/demo/synthesis-plan": reason });
    render(<Page />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit the plan" }));
    await userEvent.click(screen.getByRole("button", { name: "Save as plan v2" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(reason);
    expect(screen.getByRole("form", { name: "Edit the plan" })).toBeInTheDocument();
  });

  it("holds the agent's draft with the reason, and leaves the approval open, without a model connection (#995)", async () => {
    const calls = server({ view: view({ latest: { version: 1, plan: PLAN } }) });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <Page />
      </RunHeld.Provider>,
    );
    const draft = await screen.findByRole("button", { name: "Draft a new plan with the agent" });
    expect(draft).toBeDisabled();
    expect(draft).toHaveAttribute("title", OWN_MODEL_NEEDED);
    expect(screen.getByRole("button", { name: "Approve plan v1" })).toBeEnabled(); // calls no model
    await tab(/^Report$/);
    expect(screen.getByRole("button", { name: "Write the report" })).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toHaveLength(0);
  });

  it("offers a read-only member no approval", async () => {
    const calls = server({ view: view({ latest: { version: 1, plan: PLAN } }) });
    render(
      <CanWrite.Provider value={false}>
        <Page />
      </CanWrite.Provider>,
    );
    expect(await screen.findByRole("button", { name: "Approve plan v1" })).toBeDisabled();
    expect(screen.getByText(/read-only\. Approving a plan records who/)).toBeInTheDocument();
    expect(sent(calls, "POST", "/projects/demo/synthesis-plan/approve")).toHaveLength(0);
  });

  it("approves a version by name, and shows a refusal's reason", async () => {
    const reason = "the synthesis report awaits review under the approved plan; send it back before approving another plan";
    const calls = server({ view: view({ latest: { version: 1, plan: PLAN } }) }, { "/projects/demo/synthesis-plan/approve": reason });
    render(<Page />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve plan v1" }));
    expect(sent(calls, "POST", "/projects/demo/synthesis-plan/approve")[0].body).toEqual({ by: "dana", version: 1 });
    expect(await screen.findByRole("alert")).toHaveTextContent(reason);
  });

  it("an approved plan enables the report and says who approved it", async () => {
    server({ view: view({ blocked: null, latest: { version: 1, plan: PLAN }, approved: APPROVED }) });
    render(<Page />);
    expect(await screen.findByText("Plan v1, approved by dana on 2026-12-13, after data extraction.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Write the report" })).toBeEnabled(); // nothing holds it: it comes first
    await tab(/^Plan · approved$/);
    expect(screen.queryByRole("button", { name: /Approve plan/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId("synthesis-blocked")).not.toBeInTheDocument();
  });

  it("stays on the plan when it is approved, and says what comes next in the tabs (#1030)", async () => {
    const state = { view: view({ latest: { version: 1, plan: PLAN } }) };
    server(state);
    render(<Page />);
    const approve = await screen.findByRole("button", { name: "Approve plan v1" });
    expect(screen.getByRole("tab", { name: "Plan · to approve" })).toHaveAttribute("aria-selected", "true");
    state.view = view({ blocked: null, latest: { version: 1, plan: PLAN }, approved: APPROVED });
    await userEvent.click(approve);
    expect(await screen.findByRole("tab", { name: "Plan · approved" })).toHaveAttribute("aria-selected", "true");
    expect(await plan()).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Certainty · to rate" })).toBeInTheDocument();
  });

  it("says that an approved plan the protocol has outgrown is to be drafted again, and why", async () => {
    const why = "synthesis plan v1 no longer fits protocol v2 (outcomes in no group: O3); approve a new plan";
    const state = { view: view({ blocked: why, latest: { version: 1, plan: PLAN }, approved: APPROVED }) };
    server(state);
    const { unmount } = render(<Page />);
    expect(await within(await plan()).findByText(`${why}.`)).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Report", "Plan · to draft again", "Certainty", "Reporting details"]);
    unmount();
    state.view = { ...state.view, latest: { version: 2, plan: PLAN } }; // drafted: it waits for a person
    render(<Page />);
    expect(await screen.findByRole("tab", { name: "Plan · to approve" })).toBeInTheDocument();
  });

  it("a newer unapproved version says which version is approved", async () => {
    server({ view: view({ blocked: null, latest: { version: 2, plan: PLAN }, approved: APPROVED }) });
    render(<Page />);
    await tab(/^Plan · to approve$/);
    expect(await screen.findByText("Plan v2 is not approved; v1 is the approved plan.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Approve plan v2" })).toBeEnabled();
  });
});

describe("Certainty (adapted from GRADE)", () => {
  const rated = (rows: CertaintyRow[]) =>
    view({ blocked: null, latest: { version: 1, plan: PLAN }, approved: APPROVED, certainty: { version: 1, plan_version: 1, rows } });

  it("waits for an approved plan, then rates with the agent", async () => {
    const state = { view: view({ latest: { version: 1, plan: PLAN } }) };
    const calls = server(state);
    const { unmount } = render(<Page />);
    await tab(/^Certainty/);
    const panel = await screen.findByRole("region", { name: "Certainty (adapted from GRADE)" });
    expect(within(panel).getByRole("heading", { name: "Certainty (adapted from GRADE)" })).toBeInTheDocument();
    expect(within(panel).getByText(/Approve a synthesis plan first/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button")).not.toBeInTheDocument();
    unmount();
    state.view = view({ blocked: null, latest: { version: 1, plan: PLAN }, approved: APPROVED });
    render(<Page />);
    await tab(/^Certainty/);
    await userEvent.click(await screen.findByRole("button", { name: "Rate certainty with the agent" }));
    expect(sent(calls, "POST", "/projects/demo/certainty/run")).toHaveLength(1);
  });

  it("holds the rating with the reason, and leaves overrides open, without a model connection (#995)", async () => {
    const calls = server({ view: rated([row("O1")]) });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <Page />
      </RunHeld.Provider>,
    );
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    const rate = screen.getByRole("button", { name: "Rate again with the agent" });
    expect(rate).toBeDisabled();
    expect(rate).toHaveAttribute("title", OWN_MODEL_NEEDED);
    await userEvent.selectOptions(within(defects).getByLabelText("Certainty for Defects"), "moderate");
    await userEvent.type(within(defects).getByLabelText("Reason for Defects"), "large consistent effect");
    expect(within(defects).getByRole("button", { name: "Override" })).toBeEnabled(); // calls no model
    expect(sent(calls, "POST", "/projects/demo/certainty/run")).toHaveLength(0);
  });

  it("names the studies a rating rests on by their papers' titles, and by id until the library is read", async () => {
    const papers = [
      { id: "p-long", title: "LongBench" },
      { id: "p-two", title: "A second benchmark" },
    ];
    server({ view: rated([row("O1")]), papers });
    const { unmount } = render(<Page />);
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    expect(await within(defects).findByText("Studies: LongBench; A second benchmark")).toBeInTheDocument();
    unmount();
    server({ view: rated([row("O1")]) }); // a server that does not give the library: the ids stand in
    render(<Page />);
    await tab(/^Certainty/);
    const again = await screen.findByRole("region", { name: "Certainty of Defects" });
    expect(within(again).getByText("Studies: p-long; p-two")).toBeInTheDocument();
  });

  it("says in the tab that it is rated, or to rate again under a newer plan", async () => {
    server({ view: rated([row("O1")]) });
    const { unmount } = render(<Page />);
    expect(await screen.findByRole("tab", { name: "Certainty · rated" })).toBeInTheDocument();
    unmount();
    server({ view: { ...rated([row("O1")]), latest: { version: 2, plan: PLAN }, approved: { ...APPROVED, version: 2 } } });
    render(<Page />);
    expect(await screen.findByRole("tab", { name: "Certainty · to rate again" })).toBeInTheDocument();
  });

  it("shows each row's start, domains with reasons, appraisal records and computed default", async () => {
    const notAssessed = row("O2", {
      domains: { ...row("O2").domains, risk_of_bias: domain("not_assessed", "No appraisal records for these studies.") },
      default: "low",
    });
    server({ view: rated([row("O1"), notAssessed]) });
    render(<Page />);
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    const start = within(defects).getByRole("row", { name: /Starting level/ });
    expect(start).toHaveTextContent("Low");
    expect(start).toHaveTextContent("p-two is a case study, not randomized.");
    const rob = within(defects).getByRole("row", { name: /Study quality \(risk of bias\)/ });
    expect(rob).toHaveTextContent("Serious");
    expect(rob).toHaveTextContent("p-two scored low on quality. Appraisal records: ap-7");
    for (const name of ["Consistency", "Directness", "Imprecise or sparse data", "Reporting bias"])
      expect(within(defects).getByRole("row", { name: new RegExp(name) })).toHaveTextContent("No serious concern");
    expect(within(defects).getByText("Computed default:")).toHaveTextContent("Computed default: Very low");
    const effort = screen.getByRole("region", { name: "Certainty of Effort" });
    const unassessed = within(effort).getByRole("row", { name: /risk of bias/ });
    expect(unassessed).toHaveTextContent("Not assessed");
    expect(unassessed).toHaveTextContent("No appraisal records for these studies.");
  });

  it("overrides with a required reason and name", async () => {
    const calls = server({ view: rated([row("O1")]) });
    render(<Page />);
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    const override = within(defects).getByRole("button", { name: "Override" });
    expect(override).toBeDisabled();
    expect(within(defects).getByText("An override needs a reason.")).toBeInTheDocument();
    await userEvent.selectOptions(within(defects).getByLabelText("Certainty for Defects"), "moderate");
    await userEvent.type(within(defects).getByLabelText("Reason for Defects"), "large consistent effect");
    await userEvent.click(override);
    expect(sent(calls, "POST", "/projects/demo/certainty/override")[0].body).toEqual({
      by: "dana",
      outcome: "O1",
      level: "moderate",
      reason: "large consistent effect",
    });
  });

  it("after a re-rate the level picker starts at the new default", async () => {
    const state = { view: rated([row("O1")]) };
    server(state);
    function Bumped() {
      const [revision, setRevision] = useState(0);
      return (
        <>
          <button type="button" onClick={() => setRevision((n) => n + 1)}>
            reload
          </button>
          <SynthesisPage slug="demo" person="dana" status={STATUS} revision={revision} onChanged={() => undefined} />
        </>
      );
    }
    render(<Bumped />);
    expect(await screen.findByLabelText("Certainty for Defects")).toHaveValue("very_low");
    state.view = { ...rated([row("O1", { default: "moderate" })]), certainty: { version: 2, plan_version: 1, rows: [row("O1", { default: "moderate" })] } };
    await userEvent.click(screen.getByRole("button", { name: "reload" }));
    await waitFor(() => expect(screen.getByLabelText("Certainty for Defects")).toHaveValue("moderate"));
  });

  it("shows an override and clears it with a reason", async () => {
    const overridden = row("O1", { override: { level: "moderate", reason: "large effect", by: "dana", time: "2026-12-13T11:00:00Z" } });
    const calls = server({ view: rated([overridden]) });
    render(<Page />);
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    expect(within(defects).getByTestId("override")).toHaveTextContent("Overridden to Moderate by dana: large effect");
    expect(within(defects).getByRole("heading", { level: 4 })).toHaveTextContent("Moderate");
    await userEvent.type(within(defects).getByLabelText("Reason for Defects"), "the effect was not large after all");
    await userEvent.click(within(defects).getByRole("button", { name: "Clear the override" }));
    expect(sent(calls, "POST", "/projects/demo/certainty/override")[0].body).toMatchObject({ outcome: "O1", level: null });
  });

  it("a read-only member cannot override a rating, and is told it is their role (#823)", async () => {
    const calls = server({ view: rated([row("O1")]) });
    render(
      <CanWrite.Provider value={false}>
        <Page />
      </CanWrite.Provider>,
    );
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    await userEvent.type(within(defects).getByLabelText("Reason for Defects"), "why");
    expect(within(defects).getByRole("button", { name: "Override" })).toBeDisabled();
    // a reason is typed, so it is not the reason that is missing
    expect(within(defects).getByText("Your role in this review is read-only, so you cannot override a rating.")).toBeInTheDocument();
    expect(sent(calls, "POST", "/projects/demo/certainty/override")).toHaveLength(0);
  });

  it("shows the API's reason when an override is refused", async () => {
    server({ view: rated([row("O1")]) }, { "/projects/demo/certainty/override": "no certainty row for outcome O1" });
    render(<Page />);
    await tab(/^Certainty/);
    const defects = await screen.findByRole("region", { name: "Certainty of Defects" });
    await userEvent.type(within(defects).getByLabelText("Reason for Defects"), "why");
    await userEvent.click(within(defects).getByRole("button", { name: "Override" }));
    expect(await within(defects).findByRole("alert")).toHaveTextContent("no certainty row for outcome O1");
  });

  it("after sign-off the plan and certainty are shown without actions", async () => {
    server({ view: rated([row("O1")]) });
    render(<Page status={{ ...STATUS, checkpoint: "done", status: "approved", done: true }} />);
    await tab(/^Certainty$/);
    expect(await screen.findByRole("region", { name: "Certainty of Defects" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Override|Rate/ })).not.toBeInTheDocument();
    await tab(/^Plan$/);
    expect(within(await plan()).queryByRole("button")).not.toBeInTheDocument();
  });
});
