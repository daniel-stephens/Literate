import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DualPhase, FulltextReport, ProjectStatus } from "../../api";
import { dualBlockers, useDual } from "./DualScreening";
import { FilterSteps } from "./FulltextPage";
import StageView from "../../StageView";

// Independent blind screening on the Filter page (H8-4b): no one-click agreement, the verdict
// hidden until the person decides and shown after, and the Disagreements panel.

const SYSTEMATIC = ["project", "scoping", "gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis", "done"];

function status(checkpoint: string, state: ProjectStatus["status"], reviewType = "systematic"): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: reviewType,
    settings_bundle: reviewType,
    protocol_version: 1,
    checkpoint,
    checkpoints: reviewType === "systematic" ? SYSTEMATIC : undefined,
    status: state,
    done: false,
    papers: 3,
    decisions: 0,
    answers: 0,
    spent_usd: 0,
    send_back_notes: [],
  };
}

const CRITERIA = [
  { id: "I1", kind: "inclusion", text: "Evaluates an LLM" },
  { id: "E1", kind: "exclusion", text: "Not in English" },
];

const LIBRARY = [
  { id: "p-a", title: "Disputed paper" },
  { id: "p-b", title: "Blind paper" },
  { id: "p-c", title: "Agreed paper" },
];

const agent = (paper_id: string, decision: string, reason = `the agent's reason for ${paper_id}`) => ({
  paper_id,
  decision,
  criterion: "I1",
  confidence: 0.7,
  reason,
  checks: [],
});

const mine = (paper_id: string, decision: string) => ({ paper_id, decision, criterion: "manual", reason: `my reason for ${paper_id}`, by: "dana" });

/** The filter draft in a blind review: p-b's verdict is withheld; p-a and p-c were decided blind. */
const BLIND = {
  slug: "demo",
  checkpoint: "filter",
  criteria: CRITERIA,
  decisions: [agent("p-a", "include"), agent("p-c", "include")],
  human_decisions: [mine("p-a", "exclude"), mine("p-c", "include")],
  hidden: ["p-b"],
  calibration: { sample: [], labelled: [], screened: [], n: 0, agreement: null, kappa: null, disagreements: [] },
  checks_due: [],
};

/** The same draft once the person decided p-b blind: the server now gives the agent's verdict. */
const REVEALED = {
  ...BLIND,
  decisions: [...BLIND.decisions, agent("p-b", "exclude", "the agent's revealed reason")],
  human_decisions: [...BLIND.human_decisions, mine("p-b", "include")],
  hidden: [],
};

const PHASE: DualPhase = {
  stage: "filter",
  candidates: 3,
  without_blind: ["p-b"],
  pairs: 2,
  agreement: 0.5,
  kappa: 0.4,
  prevalence: 0.5,
  final_includes: 2,
  recall: 1,
  disagreements: [
    {
      paper_id: "p-a",
      person: "exclude",
      person_criterion: "manual",
      person_reason: "my reason for p-a",
      agent: "include",
      agent_criterion: "I1",
      agent_reason: "the agent's reason for p-a",
      adjudication: null,
      adjudicated_by: null,
      adjudication_reason: null,
      settled: false,
    },
  ],
  unsettled: 1,
};

const SETTLED: DualPhase = {
  ...PHASE,
  without_blind: [],
  disagreements: [{ ...PHASE.disagreements[0], adjudication: "include", adjudicated_by: "dana", adjudication_reason: "it does evaluate one", settled: true }],
  unsettled: 0,
};

type Call = { method: string; path: string; body: unknown };

const REFUSED = "filter cannot be approved: 1 papers have no blind decision (p-b); 1 disagreements are unsettled (p-a)";

function server({
  state = "drafting" as ProjectStatus["status"],
  checkpoint = "filter",
  reviewType = "systematic",
  dual = true as boolean | null | "error",
  draft = BLIND as unknown,
  after = REVEALED as unknown,
  phases = [PHASE] as DualPhase[],
  settled = [SETTLED] as DualPhase[],
  reports = [] as FulltextReport[],
  afterReports = [] as FulltextReport[],
} = {}) {
  let changed = false;
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      const key = `${method} ${path}`;
      if (key === "GET /projects/demo") return json(status(checkpoint, state, reviewType));
      if (key === "GET /projects/demo/checkpoints/filter") return json(changed ? after : draft);
      if (key === "GET /projects/demo/papers") return json({ papers: LIBRARY });
      const paper = /^\/projects\/demo\/papers\/([^/]+)$/.exec(path);
      if (method === "GET" && paper) return json({ ...LIBRARY.find((p) => p.id === paper[1]), abstract: `Abstract of ${paper[1]}` });
      if (key === "GET /projects/demo/dual") {
        if (dual === "error") return json({ detail: "the project is locked" }, 500);
        return dual === null ? json({ detail: "Not Found" }, 404) : json({ dual, phases: changed ? settled : phases });
      }
      if (key === "GET /projects/demo/fulltext") return json({ reports: changed ? afterReports : reports, counts: COUNTS });
      if (key === "POST /projects/demo/checkpoints/filter/approve") return json({ detail: REFUSED }, 409);
      // the status pill's own connection check is a POST too, and records nothing: only a decision
      // or an adjudication, below, changes what the server then answers
      if (path === "/config/llm/check") return json({ runtime: null, active: true, reason: null, model: null, model_listed: null, models: [], base_url: null, ms: 1 });
      if (method === "POST") {
        changed = true;
        return json({ recorded: [], adjudication: {} });
      }
      if (path === "/config") return json({ runtimes: [], connectors: [], problems: [] });
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (key === "GET /projects/demo/screening/guide") return json({ adopted: null, versions: [] });
      if (key === "GET /projects/demo/screening/rounds") {
        return json({ rounds: [], sample: [], labelled: [], size: 20, can_start: false, classic: false, why_not: "label first", waiting: null, disagreements: [] });
      }
      if (key === "GET /projects/demo/screening/notes") return json({ notes: [] });
      if (key === "GET /projects/demo/screening/overturns") return json({ overturns: [], since_guide: 0, batch: 5, stale: 0 });
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

const COUNTS = { sought: 1, not_retrieved: 0, assessed: 1, excluded: {}, unsure: 0, waiting: 0, included_reports: 0, included_studies: 0 };

const posted = (calls: Call[], suffix: string) => calls.filter((c) => c.method === "POST" && c.path.endsWith(suffix));

async function openFilter(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  return screen.findByRole("region", { name: "Papers" });
}

afterEach(() => vi.unstubAllGlobals());

describe("what blind screening still asks for before approval", () => {
  it("names the papers without a blind decision and the open disagreements, and nothing once settled", () => {
    // the page's "Before you can approve" must not say Ready while approval waits for these
    expect(dualBlockers(PHASE)).toEqual(["1 paper without your blind decision", "1 disagreement to settle (below)"]);
    expect(dualBlockers(SETTLED)).toEqual([]);
    expect(dualBlockers(null)).toEqual([]); // a review that screens alone
    // a paper the page already lists, or one the server does not wait for, is not counted again
    expect(dualBlockers(PHASE, (paper) => paper === "p-b")).toEqual(["1 disagreement to settle (below)"]);
    expect(dualBlockers(PHASE, () => false, "it is locked")).toHaveLength(1);
  });

  const before = () => screen.findByRole("region", { name: "Before you approve" });

  it("is listed on the Filter page, which does not say Ready, and a paper is not listed twice", async () => {
    // review of #774, R1-2 and R1-4: p-b has no decision at all, which the page's own line says
    server({ state: "awaiting_review" });
    await openFilter();
    const block = await before();
    await waitFor(() => expect(block).toHaveTextContent("1 disagreement to settle (below)"));
    expect(block).toHaveTextContent("1 paper has no decision");
    expect(block).not.toHaveTextContent("without your blind decision");
    expect(block).not.toHaveTextContent("Ready to approve");
  });

  it("does not say Ready on the Filter page when blind screening could not be read", async () => {
    server({ state: "awaiting_review", dual: "error", draft: REVEALED });
    await openFilter();
    const block = await before();
    await waitFor(() => expect(block).toHaveTextContent("Blind screening could not be loaded"));
    expect(block).not.toHaveTextContent("Ready to approve");
  });
});

describe("blind screening at title and abstract (H8-4)", () => {
  it("says the withheld verdict is hidden until you decide, and offers no agreement", async () => {
    server();
    const queue = await openFilter();
    await userEvent.click(within(queue).getByRole("button", { name: /Blind paper/ }));
    const panel = await screen.findByRole("region", { name: "Screening Blind paper" });
    expect(within(panel).getByText(/Hidden until you decide/)).toBeInTheDocument();
    expect(within(panel).queryByText(/has not screened this paper/)).not.toBeInTheDocument();
    expect(within(queue).getByText("Agent: hidden")).toBeInTheDocument();
    expect(screen.getByText("1 hidden until you decide")).toBeInTheDocument();
    expect(within(queue).queryByText(/agree with the agent/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Agree with the agent/ })).not.toBeInTheDocument();
  });

  it("offers no agreement on a paper whose verdict shows either", async () => {
    server({ draft: { ...BLIND, human_decisions: [], hidden: [] } });
    const queue = await openFilter();
    await userEvent.click(within(queue).getByRole("button", { name: /Agreed paper/ }));
    const panel = await screen.findByRole("region", { name: "Screening Agreed paper" });
    expect(within(panel).getByText("the agent's reason for p-c")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Agree with the agent/ })).not.toBeInTheDocument();
  });

  it("shows the agent's verdict once the person's blind decision is saved", async () => {
    const calls = server();
    const queue = await openFilter();
    await userEvent.click(within(queue).getByRole("button", { name: /Blind paper/ }));
    const panel = await screen.findByRole("region", { name: "Screening Blind paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Include/ }));
    await userEvent.type(within(panel).getByRole("textbox", { name: "Reason" }), " fits");
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() => expect(posted(calls, "/decisions")).toHaveLength(1));
    const after = await screen.findByRole("region", { name: "Screening Blind paper" });
    expect(await within(after).findByText("the agent's revealed reason")).toBeInTheDocument();
    expect(within(after).queryByText(/Hidden until you decide/)).not.toBeInTheDocument();
  });

  it("keeps a scoping review's blind check out of the blind screening wording", async () => {
    server({ reviewType: "scoping", dual: false });
    const queue = await openFilter();
    await userEvent.click(within(queue).getByRole("button", { name: /Blind paper/ }));
    await screen.findByRole("region", { name: "Screening Blind paper" });
    expect(screen.queryByText(/This review screens blind/)).not.toBeInTheDocument();
    expect(screen.queryByText(/hidden until you decide/)).not.toBeInTheDocument();
  });

  it("keeps one-click agreement in a review that screens alone", async () => {
    server({ reviewType: "scoping", dual: false, draft: { ...BLIND, human_decisions: [], hidden: [] } });
    const queue = await openFilter();
    await userEvent.click(within(queue).getByRole("button", { name: /Agreed paper/ }));
    const panel = await screen.findByRole("region", { name: "Screening Agreed paper" });
    expect(within(panel).getByRole("button", { name: /Agree with the agent/ })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Disagreements" })).not.toBeInTheDocument();
  });
});

describe("the Disagreements panel (H8-4)", () => {
  it("lists each disagreement with both decisions and their reasons, and the phase's figures", async () => {
    server();
    await openFilter();
    const panel = await screen.findByRole("region", { name: "Disagreements" });
    const item = within(panel).getByRole("listitem", { name: "Disagreement on Disputed paper" });
    expect(item).toHaveTextContent(/You, blind:\s*Exclude\s*my reason for p-a/);
    expect(item).toHaveTextContent(/The agent, before you saw it:\s*Include\s*I1 Evaluates an LLM\s*the agent's reason for p-a/);
    const figures = within(panel).getByLabelText("Agreement figures");
    const value = (label: string) => within(figures).getByText(label).nextElementSibling?.textContent;
    expect(value("Agreement")).toBe("50% of 2 papers");
    expect(value("Cohen's κ")).toBe("0.40, fair");
    expect(value("Prevalence of includes")).toBe("50%");
    expect(value("The agent's recall")).toBe("100% of 2 final includes");
    expect(panel).toHaveTextContent("1 paper without your blind decision; 1 disagreement to settle. Approval waits for both.");
  });

  it("records an adjudication as the logged-in person, with no name to type, and shows it settled (H12-3)", async () => {
    const calls = server();
    await openFilter();
    const panel = await screen.findByRole("region", { name: "Disagreements" });
    const form = within(panel).getByRole("form", { name: "Settle Disputed paper" });
    expect(within(form).queryByRole("textbox", { name: "Adjudicator" })).not.toBeInTheDocument();
    expect(form).toHaveTextContent("Settled as dana.");
    await userEvent.click(within(form).getByRole("radio", { name: "Include" }));
    await userEvent.type(within(form).getByRole("textbox", { name: "Reason" }), "it does evaluate one");
    await userEvent.click(within(form).getByRole("button", { name: "Settle" }));
    await waitFor(() => expect(posted(calls, "/dual/adjudications")).toHaveLength(1));
    expect(posted(calls, "/dual/adjudications")[0].body).toEqual({
      by: "dana",
      stage: "filter",
      paper: "p-a",
      decision: "include",
      criterion: "manual",
      reason: "it does evaluate one",
    });
    const item = await within(panel).findByText(/Settled by dana:/);
    expect(item.closest(".decided")).toHaveTextContent("it does evaluate one");
  });

  it("explains a refused approval with the API's count message", async () => {
    server({ state: "awaiting_review" });
    await openFilter();
    await screen.findByRole("region", { name: "Disagreements" });
    await userEvent.click(screen.getByRole("button", { name: /^Approve/ }));
    const panel = screen.getByRole("region", { name: "Disagreements" });
    const alert = await within(panel).findByRole("alert");
    expect(alert).toHaveTextContent("Approval was refused.");
    expect(alert).toHaveTextContent(REFUSED);
  });

  it("says so when blind screening cannot be loaded", async () => {
    server({ dual: "error" });
    await openFilter();
    expect(await screen.findByText("Blind screening could not be loaded: the project is locked")).toBeInTheDocument();
  });

  it("is absent when the server has no blind screening route", async () => {
    server({ dual: null });
    await openFilter();
    await screen.findByRole("region", { name: "Screening progress" });
    expect(screen.queryByRole("region", { name: "Disagreements" })).not.toBeInTheDocument();
  });
});

describe("blind screening at full text (H8-4)", () => {
  const record = (paper_id: string, decision: string, by: string, reason: string) => ({
    paper_id,
    stage: "filter.fulltext",
    decision,
    criterion: decision === "exclude" ? "E1" : "manual",
    confidence: 0.8,
    reason,
    by,
    checks: [],
  });
  const HIDDEN: FulltextReport[] = [{ paper: "p-a", retrieval: "retrieved", study: "p-a", agent: null, final: null, hidden: true }];
  const SHOWN: FulltextReport[] = [
    {
      paper: "p-a",
      retrieval: "retrieved",
      study: "p-a",
      agent: record("p-a", "exclude", "fulltext-agent", "the agent's full-text reason") as never,
      final: { decision: record("p-a", "include", "dana", "fits") as never, source: "person" },
      hidden: false,
    },
  ];
  const FULL: DualPhase = {
    ...PHASE,
    stage: "filter.fulltext",
    without_blind: [],
    disagreements: [{ ...PHASE.disagreements[0], person: "include", agent: "exclude", agent_criterion: "E1", settled: false }],
  };

  function fulltext(state: ProjectStatus["status"] = "drafting") {
    return render(
      <FilterSteps slug="demo" person="dana" status={status("filter.fulltext", state)} revision={0} onChanged={() => {}} />,
    );
  }

  it("lists an open disagreement before approval, and does not say Ready", async () => {
    server({ checkpoint: "filter.fulltext", reports: SHOWN, phases: [PHASE, FULL] });
    fulltext("awaiting_review");
    const block = await screen.findByRole("region", { name: "Before you approve" });
    await waitFor(() => expect(block).toHaveTextContent("1 disagreement to settle (below)"));
    expect(block).not.toHaveTextContent("Ready to approve");
  });

  it("says Ready when the only report without a blind decision is one the server does not wait for", async () => {
    // review of #774, R1-1: a report of a linked study settled by another report stays in
    // `without_blind`, but neither the server nor the page's own check waits for it
    // p-b is a second report of p-a's study, which the person included: p-b itself is undecided
    const other = { paper: "p-b", retrieval: "retrieved" as const, study: "p-a", agent: null, final: null, hidden: false };
    const linked = { ...FULL, without_blind: ["p-b"], disagreements: [] };
    server({ checkpoint: "filter.fulltext", reports: [...SHOWN, other], phases: [PHASE, linked] });
    fulltext("awaiting_review");
    await screen.findByRole("region", { name: "Disagreements" }); // blind screening has been read
    const block = await screen.findByRole("region", { name: "Before you approve" });
    expect(block).toHaveTextContent("Ready to approve");
    expect(block).not.toHaveTextContent("needs your decision");
    expect(block).not.toHaveTextContent("without your blind decision");
    // the panel agrees (#796): it does not say approval waits for that report
    const panel = screen.getByRole("region", { name: "Disagreements" });
    expect(panel).not.toHaveTextContent("without your blind decision");
    expect(panel).not.toHaveTextContent("Approval waits for both");
  });

  it("still counts an unlinked report without a blind decision beside one its link settled (#796)", async () => {
    // p-b is settled by its study's link; p-z is a report of its own, undecided: approval waits for it
    const other = { paper: "p-b", retrieval: "retrieved" as const, study: "p-a", agent: null, final: null, hidden: false };
    const alone = { paper: "p-z", retrieval: "retrieved" as const, study: "p-z", agent: null, final: null, hidden: false };
    const both = { ...FULL, without_blind: ["p-b", "p-z"], disagreements: [] };
    server({ checkpoint: "filter.fulltext", reports: [...SHOWN, other, alone], phases: [PHASE, both] });
    fulltext("awaiting_review");
    const panel = await screen.findByRole("region", { name: "Disagreements" });
    expect(panel).toHaveTextContent("1 paper without your blind decision");
    expect(panel).toHaveTextContent("Approval waits for both");
  });

  it("hides the verdict until the person decides, then shows it, with no agreement", async () => {
    const calls = server({ checkpoint: "filter.fulltext", reports: HIDDEN, afterReports: SHOWN, phases: [PHASE, FULL], settled: [PHASE, FULL] });
    fulltext();
    const panel = await screen.findByRole("region", { name: "Full text of Disputed paper" });
    expect(within(panel).getByText(/Hidden until you decide/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Agree with the agent" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Papers" })).getByText("Agent: hidden")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("radio", { name: "Include" }));
    await userEvent.type(within(panel).getByRole("textbox", { name: "Reason" }), "fits");
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() => expect(posted(calls, "/fulltext/decisions")).toHaveLength(1));
    const after = await screen.findByRole("region", { name: "Full text of Disputed paper" });
    expect(await within(after).findByText("the agent's full-text reason")).toBeInTheDocument();
    expect(within(after).queryByRole("button", { name: "Agree with the agent" })).not.toBeInTheDocument();
  });

  it("settles a full-text disagreement with exactly one exclusion reason", async () => {
    const calls = server({ checkpoint: "filter.fulltext", reports: SHOWN, phases: [PHASE, FULL] });
    fulltext();
    const panel = await screen.findByRole("region", { name: "Disagreements" });
    expect(within(panel).getByRole("listitem", { name: "Disagreement on Disputed paper" })).toHaveTextContent(
      /The agent, before you saw it:\s*Exclude\s*E1 Not in English/,
    );
    const form = within(panel).getByRole("form", { name: "Settle Disputed paper" });
    await userEvent.click(within(form).getByRole("radio", { name: "Exclude" }));
    await userEvent.type(within(form).getByRole("textbox", { name: "Reason" }), "French only");
    expect(within(form).getByRole("button", { name: "Settle" })).toBeDisabled(); // one reason first
    await userEvent.click(within(form).getByRole("radio", { name: /E1 Not in English/ }));
    await userEvent.click(within(form).getByRole("button", { name: "Settle" }));
    await waitFor(() => expect(posted(calls, "/dual/adjudications")).toHaveLength(1));
    expect(posted(calls, "/dual/adjudications")[0].body).toMatchObject({ stage: "filter.fulltext", decision: "exclude", criterion: "E1", by: "dana" });
  });
});

describe("useDual (#887)", () => {
  it("shows a load that answers while a later one still runs", async () => {
    const answers: ((value: Response) => void)[] = [];
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve))));
    const dual = (n: number) => new Response(JSON.stringify({ dual: true, phases: [{ stage: "filter", n }] }));
    const { result, rerender } = renderHook(({ revision }) => useDual("demo", revision), { initialProps: { revision: 0 } });
    rerender({ revision: 1 }); // an event before the first load answers
    await waitFor(() => expect(answers).toHaveLength(2));
    await act(async () => answers[0](dual(1)));
    // before #887 the first load was dropped once the second started
    expect(result.current[0]?.phases[0]).toMatchObject({ n: 1 });
    await act(async () => answers[1](dual(2)));
    expect(result.current[0]?.phases[0]).toMatchObject({ n: 2 });
  });
});
