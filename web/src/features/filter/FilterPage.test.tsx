import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import StageView from "../../StageView";
import type { ProjectStatus } from "../../api";
import { FakeEventSource } from "../../setupTests";
import { OWN_MODEL_NEEDED } from "../../access";
import { withoutModelConnection } from "../../runHeld.testing";

function status(state: ProjectStatus["status"]): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "scoping",
    settings_bundle: "scoping",
    protocol_version: 1,
    checkpoint: "filter",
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
  { id: "p-cal", title: "Calibration paper" },
  { id: "p-due", title: "Unsure paper" },
  { id: "p-done", title: "Settled paper" },
];

const agent = (paper_id: string, decision: string) => ({
  paper_id,
  decision,
  criterion: "I1",
  confidence: 0.7,
  reason: `the agent's reason for ${paper_id}`,
  checks: [{ id: "I1", verdict: decision === "include" ? "met" : "unclear", reason: "checked I1" }],
});

/** The draft once the agent has screened: p-cal is an unlabelled calibration paper, p-due is due. */
const SCREENED = {
  slug: "demo",
  checkpoint: "filter",
  criteria: CRITERIA,
  decisions: [agent("p-cal", "include"), agent("p-due", "unsure"), agent("p-done", "include")],
  human_decisions: [{ paper_id: "p-done", decision: "include", criterion: "I1", reason: "fits", by: "dana" }],
  calibration: { sample: ["p-cal", "p-done"], labelled: ["p-done"], screened: ["p-cal", "p-done"], n: 1, agreement: 1, kappa: 0.7, disagreements: [] },
  final: { include: 2, exclude: 0, unsure: 1, by_people: 1 },
  checks_due: ["p-due"],
};

type Call = { method: string; path: string; body: unknown };

function server(state: ProjectStatus["status"], draft: unknown, routes: Record<string, unknown> = {}, library: { id: string; title: string }[] = LIBRARY) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "/projects/demo") return json(status(state));
      if (method === "GET" && path === "/projects/demo/checkpoints/filter") return json(draft);
      if (method === "GET" && path === "/projects/demo/papers") return json({ papers: library });
      const paper = /^\/projects\/demo\/papers\/([^/]+)$/.exec(path);
      if (method === "GET" && paper) return json({ ...library.find((p) => p.id === paper[1]), abstract: `Abstract of ${paper[1]}` });
      if (path === "/config") return json({ runtimes: [], connectors: [], problems: [] });
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (path === "/config/llm/check") return json({ runtime: null, active: true, reason: null, model: null, model_listed: null, models: [], base_url: null, ms: 1 });
      const key = `${method} ${path}`;
      if (key in routes) return json(routes[key]);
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

afterEach(() => vi.unstubAllGlobals());

async function open(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  return screen.findByRole("region", { name: "Papers" });
}

describe("Filter page", () => {
  it("draws only the queue rows near its view in a long queue, with the open paper and the queue's size (H14-3b)", async () => {
    const library = Array.from({ length: 2000 }, (_, i) => ({ id: `p-${i}`, title: `Paper ${String(i).padStart(4, "0")}` }));
    const draft = {
      ...SCREENED,
      decisions: library.map((p) => agent(p.id, "include")),
      human_decisions: [],
      calibration: { sample: [], labelled: [], screened: library.map((p) => p.id), n: 0, agreement: null, kappa: null, disagreements: [] },
      final: { include: 2000, exclude: 0, unsure: 0, by_people: 0 },
      checks_due: [],
    };
    // the last paper waits for the person: "Needs you" shows it alone, open beside the queue
    server("awaiting_review", { ...draft, checks_due: ["p-1999"] }, {}, library);
    await open();
    const queue = await screen.findByRole("region", { name: "Papers" });
    const rows = () => within(queue).queryAllByRole("button", { name: /^Paper \d{4}/ });
    await waitFor(() => expect(rows().map((b) => b.textContent)).toEqual([expect.stringMatching(/^Paper 1999/)]));
    // all 2,000: a few dozen drawn from the top, room for the rest, and the open paper still drawn
    await userEvent.click(within(queue).getByRole("button", { name: /^All/ }));
    await waitFor(() => expect(rows().length).toBeGreaterThan(5));
    expect(rows().length).toBeLessThan(100);
    // what needs the person comes first, so the open paper is drawn at the top; the rest follow
    expect(rows()[0]).toHaveTextContent(/^Paper 1999/);
    expect(rows()[1]).toHaveTextContent(/^Paper 0000/);
    expect(queue.querySelector("li[data-spacer]")).not.toBeNull();
    // a screen reader hears the whole queue's size and each paper's place in it
    expect(rows()[1].closest("li")).toHaveAttribute("aria-setsize", "2000");
    expect(rows()[1].closest("li")).toHaveAttribute("aria-posinset", "2");
  });

  it("replaces the terminal commands with the queue, what needs you first", async () => {
    server("awaiting_review", SCREENED);
    const queue = await open();
    expect(screen.queryByText(/Continue in the terminal/)).not.toBeInTheDocument();
    expect(within(queue).getByRole("button", { name: "Needs you 2" })).toHaveAttribute("aria-pressed", "true");
    const titles = within(queue).getAllByRole("listitem").map((li) => li.querySelector(".queue-title")?.textContent);
    expect(titles).toEqual(["Unsure paper", "Calibration paper"]); // unsure first among what needs you
    await userEvent.click(within(queue).getByRole("button", { name: "All 3" }));
    expect(within(queue).getAllByRole("listitem")).toHaveLength(3);
    await userEvent.click(within(queue).getByRole("button", { name: "Unsure 1" }));
    expect(within(queue).getAllByRole("listitem")).toHaveLength(1);
  });

  it("shows the agent's checklist with each criterion's text", async () => {
    server("awaiting_review", SCREENED);
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    expect(within(panel).getByText("the agent's reason for p-due")).toBeInTheDocument();
    const checklist = within(panel).getByRole("table");
    expect(within(checklist).getByRole("rowheader")).toHaveTextContent("I1 Evaluates an LLM");
    expect(within(checklist).getByText("Unclear")).toBeInTheDocument();
    expect(await within(panel).findByText("Abstract of p-due")).toBeInTheDocument();
  });

  it("hides the agent's verdict on a calibration paper until revealed, and from the totals", async () => {
    server("awaiting_review", SCREENED);
    const queue = await open();
    await userEvent.click(within(queue).getByRole("button", { name: /Calibration paper/ }));
    const panel = await screen.findByRole("region", { name: "Screening Calibration paper" });
    expect(within(panel).queryByText("the agent's reason for p-cal")).not.toBeInTheDocument();
    expect(within(queue).getByText("Agent: hidden")).toBeInTheDocument();
    expect(screen.getByText("1 awaiting your calibration label")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Agree with the agent/ })).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Show the agent's verdict" }));
    expect(within(panel).getByText("the agent's reason for p-cal")).toBeInTheDocument();
    // the chips do not count it either: only the settled paper is an include
    await userEvent.click(within(queue).getByRole("button", { name: "Include 1" }));
    expect(within(queue).getAllByRole("listitem").map((li) => li.querySelector(".queue-title")?.textContent)).toEqual(["Settled paper"]);
  });

  it("records a decision with criteria and a reason, then opens the next paper that needs you", async () => {
    const calls = server("awaiting_review", SCREENED, { "POST /projects/demo/decisions": { recorded: [] } });
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    const save = within(panel).getByRole("button", { name: "Save decision" });
    expect(save).toBeDisabled(); // a reason is required
    const reason = within(panel).getByLabelText("Reason");
    const e1 = within(panel).getByRole("checkbox", { name: /E1 Not in English/ });
    await userEvent.click(e1); // the ticked criterion is written into the reason at once (#301)
    expect(reason).toHaveValue("E1: Not in English.");
    await userEvent.click(e1);
    expect(reason).toHaveValue("");
    await userEvent.type(reason, "Written in German.");
    await userEvent.click(e1);
    expect(reason).toHaveValue("Written in German.\nE1: Not in English.");
    await userEvent.click(save);
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/projects/demo/decisions")?.body).toEqual({
        by: "dana",
        rows: [{ paper: "p-due", decision: "exclude", criterion: "E1", reason: "Written in German.\nE1: Not in English." }],
      }),
    );
    expect(await screen.findByRole("region", { name: "Screening Calibration paper" })).toBeInTheDocument();
  });

  it("agrees with the agent from the keyboard, and keys are ignored while typing", async () => {
    const calls = server("awaiting_review", SCREENED, { "POST /projects/demo/confirmations": { confirmed: [], skipped: [] } });
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.type(within(panel).getByLabelText("Reason"), "a j");
    expect(calls.some((c) => c.path === "/projects/demo/confirmations")).toBe(false);
    expect(screen.getByRole("region", { name: "Screening Unsure paper" })).toBeInTheDocument();
    (document.activeElement as HTMLElement).blur();
    await userEvent.keyboard("a");
    await waitFor(() => expect(calls.find((c) => c.path === "/projects/demo/confirmations")?.body).toEqual({ by: "dana", papers: ["p-due"] }));
  });

  it("offers no Agree on a paper the agent could not screen (H7-1)", async () => {
    const unscreened = { ...agent("p-due", "unsure"), criterion: "unscreened", confidence: 0, checks: [] };
    const calls = server("awaiting_review", { ...SCREENED, decisions: [agent("p-cal", "include"), unscreened, agent("p-done", "include")] });
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    expect(within(panel).queryByRole("button", { name: /Agree with the agent/ })).not.toBeInTheDocument();
    await userEvent.keyboard("a");
    expect(calls.some((c) => c.path === "/projects/demo/confirmations")).toBe(false);
  });

  it("sends the person's note with a decision (H3-4c)", async () => {
    const calls = server("awaiting_review", SCREENED, { "POST /projects/demo/decisions": { recorded: [] } });
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    await userEvent.type(within(panel).getByLabelText("Reason"), " Not English.");
    await userEvent.type(within(panel).getByLabelText("Your note"), "German papers are always out");
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/projects/demo/decisions")?.body).toMatchObject({
        rows: [{ paper: "p-due", decision: "exclude", note: "German papers are always out" }],
      }),
    );
  });

  it("shows a decided paper's note", async () => {
    const decided = {
      ...SCREENED,
      human_decisions: [{ paper_id: "p-done", decision: "include", criterion: "I1", reason: "fits", by: "dana", note: "a benchmark counts" }],
    };
    server("awaiting_review", decided);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^All/ }));
    await userEvent.click(screen.getByText("Settled paper"));
    const panel = await screen.findByRole("region", { name: "Screening Settled paper" });
    expect(within(panel).getByText("a benchmark counts")).toBeInTheDocument();
  });

  it("opens a paper the learning rounds chose in the queue (H3-5c)", async () => {
    server("awaiting_review", SCREENED, {
      "GET /projects/demo/screening/rounds": {
        rounds: [],
        sample: ["p-done", "p-cal"],
        labelled: ["p-done"],
        size: 2,
        can_start: false,
        classic: false,
        why_not: "label the 1 chosen papers first",
        waiting: null,
        disagreements: [],
      },
    });
    await open();
    const rounds = await screen.findByRole("region", { name: "Learning rounds" });
    await screen.findByRole("region", { name: "Screening Unsure paper" }); // the queue starts on what needs you
    await userEvent.click(within(rounds).getByRole("button", { name: "Calibration paper" }));
    expect(await screen.findByRole("region", { name: "Screening Calibration paper" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^All/ })).toHaveAttribute("aria-pressed", "true");
  });

  it("shows a decision the server refuses, keeps the queue and the paper, and still says so after the page loads again (H14-2b2)", async () => {
    server("awaiting_review", SCREENED); // no route for the decision: the server refuses it
    const served = globalThis.fetch;
    let answered = 0; // loads of the screening whose answer has come back
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const answer = await served(url, init);
        if (url.endsWith("/checkpoints/filter")) answered += 1;
        return answer;
      }),
    );
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    await userEvent.click(within(panel).getByRole("checkbox", { name: /E1 Not in English/ }));
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    const refused = await screen.findByText("unexpected POST /projects/demo/decisions");
    expect(refused).toHaveAttribute("role", "alert");
    // nothing was saved and nothing moved: the queue and the same paper are still there
    expect(screen.getByRole("region", { name: "Papers" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Screening Unsure paper" })).toBeInTheDocument();
    // a load that works afterwards (something recorded elsewhere) does not hide the refusal
    const before = answered;
    act(() => FakeEventSource.emit("agent.run"));
    await waitFor(() => expect(answered).toBeGreaterThan(before));
    await act(async () => {}); // the answer is applied to the page
    expect(screen.getByText("unexpected POST /projects/demo/decisions")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Papers" })).toBeInTheDocument();
  });

  it("keeps the queue on screen while the page loads again after a decision (H14-2b2)", async () => {
    server("awaiting_review", SCREENED, { "POST /projects/demo/decisions": { recorded: [] } });
    const served = globalThis.fetch;
    let hold = false;
    let waiting = false; // the held load has been asked for
    let release: () => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const answer = await served(url, init);
        if (hold && url.endsWith("/checkpoints/filter")) {
          waiting = true;
          await new Promise<void>((resolve) => (release = resolve));
        }
        return answer;
      }),
    );
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    await userEvent.click(within(panel).getByRole("checkbox", { name: /E1 Not in English/ }));
    hold = true; // the load after the save stays open
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() => expect(waiting).toBe(true));
    expect(screen.getByRole("region", { name: "Papers" })).toBeInTheDocument();
    expect(screen.queryByText("Loading the screening…")).not.toBeInTheDocument();
    release();
  });

  it("shows Loading while the next paper's record loads, never the last paper's abstract", async () => {
    server("awaiting_review", SCREENED);
    const served = globalThis.fetch;
    let hold = false;
    let release: () => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const answer = await served(url, init);
        if (hold && /\/papers\/[^/?]+$/.test(url)) await new Promise<void>((resolve) => (release = resolve));
        return answer;
      }),
    );
    await open();
    const first = await screen.findByRole("region", { name: "Screening Unsure paper" });
    expect(await within(first).findByText(/^Abstract of /)).toBeInTheDocument();
    hold = true;
    await userEvent.keyboard("j");
    const panel = await screen.findByRole("region", { name: "Screening Calibration paper" });
    expect(within(panel).getByText("Loading…")).toBeInTheDocument();
    expect(within(panel).queryByText(/^Abstract of /)).not.toBeInTheDocument();
    release();
    expect(await within(panel).findByText(/^Abstract of /)).toBeInTheDocument();
  });

  it("moves with j and k, and chooses a decision with i", async () => {
    server("awaiting_review", SCREENED);
    await open();
    await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.keyboard("j");
    const panel = await screen.findByRole("region", { name: "Screening Calibration paper" });
    await userEvent.keyboard("i");
    expect(within(panel).getByRole("radio", { name: /Include/ })).toHaveAttribute("aria-checked", "true");
    expect(within(panel).getByRole("checkbox", { name: /I1/ })).toBeChecked();
    // the key did not land in the field; choosing Include wrote the inclusion criterion it ticked
    expect(within(panel).getByLabelText("Reason")).toHaveValue("I1: Evaluates an LLM.");
    await userEvent.keyboard("{Escape}");
    (document.activeElement as HTMLElement).blur();
    await userEvent.keyboard("k");
    expect(await screen.findByRole("region", { name: "Screening Unsure paper" })).toBeInTheDocument();
  });

  it("says what still blocks approval, and reads the calibration", async () => {
    server("awaiting_review", SCREENED);
    await open();
    const blockers = screen.getByRole("region", { name: "Before you approve" });
    expect(blockers).toHaveTextContent("1 calibration paper needs your label");
    expect(blockers).toHaveTextContent("1 decision needs your check");
    expect(screen.getByLabelText("Calibration result")).toHaveTextContent("100% of 1 paper; Cohen's κ 0.70, substantial agreement");
    expect(screen.getByRole("button", { name: "Approve the screening" })).toBeInTheDocument();
  });

  it("says when a labelled calibration paper still waits for the agent", async () => {
    const partial = {
      ...SCREENED,
      decisions: [agent("p-done", "include")],
      checks_due: [],
      calibration: { ...SCREENED.calibration, labelled: ["p-cal", "p-done"], screened: ["p-done"] },
      human_decisions: ["p-cal", "p-done", "p-due"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "fits", by: "dana" })),
    };
    server("awaiting_review", partial);
    await open();
    expect(screen.getByRole("region", { name: "Before you approve" })).toHaveTextContent(
      "1 calibration paper not screened by the agent yet: resume the run",
    );
  });

  it("asks for the calibration labels before the agent may run", async () => {
    const draft = { ...SCREENED, decisions: [], human_decisions: [], checks_due: [], calibration: { ...SCREENED.calibration, labelled: [], screened: [], n: 0 } };
    server("not_started", draft);
    await open();
    expect(screen.getByText(/First, label the 2 calibration papers/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run the filter agent" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    expect(screen.getByRole("button", { name: "Calibration 2" })).toHaveAttribute("aria-pressed", "true");
  });

  it("runs the agent once the sample is labelled, and resumes a stopped run", async () => {
    const labelled = { ...SCREENED, decisions: [], checks_due: [], calibration: { ...SCREENED.calibration, labelled: ["p-cal", "p-done"], screened: [] }, human_decisions: ["p-cal", "p-done"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "fits", by: "dana" })) };
    const calls = server("not_started", labelled, {
      "POST /projects/demo/checkpoints/filter/run": { job_id: "job-1" },
      "GET /projects/demo/jobs/job-1": { job_id: "job-1", state: "running" },
    });
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run the filter agent" }));
    expect(await screen.findByText(/The agent is screening/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.path === "/projects/demo/checkpoints/filter/run")).toBe(true);
    unmount();
    for (const state of ["drafting", "failed"] as const) {
      server(state, { ...labelled, decisions: [agent("p-cal", "include")] });
      const view = render(<StageView slug="demo" person="dana" />);
      expect(await screen.findByRole("button", { name: "Resume the filter agent" })).toBeEnabled();
      expect(screen.getByText(/screened 1 of 3 papers before it stopped/)).toBeInTheDocument();
      view.unmount();
    }
  });

  it("holds the run, with the reason, when the review has no model connection to run on (#995)", async () => {
    const labelled = { ...SCREENED, decisions: [], checks_due: [], calibration: { ...SCREENED.calibration, labelled: ["p-cal", "p-done"], screened: [] }, human_decisions: ["p-cal", "p-done"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "fits", by: "dana" })) };
    const calls = server("not_started", labelled);
    withoutModelConnection();
    await open();
    const run = screen.getByRole("button", { name: "Run the filter agent" });
    await waitFor(() => expect(run).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(run).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
  });

  it("shows the cost beside the run button, starts the run anyway, and warns near the budget during it (H13-5)", async () => {
    const labelled = { ...SCREENED, decisions: [], checks_due: [], calibration: { ...SCREENED.calibration, labelled: ["p-cal", "p-done"], screened: [] }, human_decisions: ["p-cal", "p-done"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "fits", by: "dana" })) };
    const estimate = {
      run: "filter", checkpoint: "filter", items: 3, unit: "paper", tokens_in_per_item: 3000, tokens_out_per_item: 500,
      source: "defaults", history_runs: 0, runtime: "openai", model: "gpt-4o-mini",
      estimates: [{ model: "gpt-4o-mini", low_usd: 1.5, high_usd: 3, configured: true, price_source: "table" }],
      budget_usd: 2, spent_usd: 1.25, left_usd: 0.75, fits: "no",
    };
    const calls = server("not_started", labelled, {
      "GET /projects/demo/cost-estimate?run=filter": estimate,
      "POST /projects/demo/checkpoints/filter/run": { job_id: "job-3" },
      "GET /projects/demo/jobs/job-3": { job_id: "job-3", state: "running" },
    });
    render(<StageView slug="demo" person="dana" />);
    const panel = await screen.findByRole("region", { name: "Cost estimate" });
    expect(panel).toHaveTextContent("Estimated cost on gpt-4o-mini: $1.50 to $3.00 for 3 papers. Budget $2.00, $0.75 left.");
    expect(within(panel).getByRole("alert")).toHaveTextContent("This run does not fit the budget");
    await userEvent.click(screen.getByRole("button", { name: "Run the filter agent" }));
    expect(await screen.findByText(/The agent is screening/)).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST" && c.path === "/projects/demo/checkpoints/filter/run")).toBe(true);
    expect(screen.queryByRole("region", { name: "Cost estimate" })).not.toBeInTheDocument();
    const record = { kind: "budget.warning", data: { threshold: 0.8, budget_usd: 2, spent_usd: 1.6, message: "80% of the budget is spent: $1.60 of $2.00" } };
    act(() => FakeEventSource.emit("budget.warning", JSON.stringify(record)));
    expect(screen.getByRole("status", { name: "Budget warnings during the run" })).toHaveTextContent(
      "Budget warning: 80% of the budget is spent: $1.60 of $2.00",
    );
  });

  it("says which papers to label when a run stops for calibration labels", async () => {
    const labelled = { ...SCREENED, decisions: [], checks_due: [], calibration: { ...SCREENED.calibration, labelled: ["p-cal", "p-done"], screened: [] }, human_decisions: ["p-cal", "p-done"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "fits", by: "dana" })) };
    server("not_started", labelled, {
      "POST /projects/demo/checkpoints/filter/run": { job_id: "job-2" },
      "GET /projects/demo/jobs/job-2": {
        job_id: "job-2",
        state: "done",
        result: { ok: false, stop_reason: "needs_labels", reason: "needs_labels: 1 of 3 calibration papers need a person's decision before the agent screens (p-new)" },
      },
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run the filter agent" }));
    expect(
      await screen.findByText(/First label the calibration papers \(shown under Calibration\): 1 of 3 calibration papers need .*\(p-new\)/, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });

  it("submits a screening done by people alone", async () => {
    const manual = {
      ...SCREENED,
      decisions: [],
      checks_due: [],
      human_decisions: LIBRARY.map((p) => ({ paper_id: p.id, decision: "include", criterion: "manual", reason: "read it", by: "dana" })),
    };
    const calls = server("not_started", manual, { "POST /projects/demo/checkpoints/filter/submit": { summary: "ok", status: "awaiting_review" } });
    await open();
    expect(screen.getByText("Not needed: people screened every paper")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Submit my screening" }));
    await waitFor(() => expect(calls.find((c) => c.path === "/projects/demo/checkpoints/filter/submit")?.body).toEqual({ by: "dana" }));
  });

  /** The agent found E1 met on both papers: p-due is shown, p-cal is an unlabelled calibration paper. */
  const EXCLUDING = {
    ...SCREENED,
    decisions: SCREENED.decisions.map((d) =>
      d.paper_id === "p-done"
        ? d
        : { ...d, decision: "exclude", criterion: "E1", checks: [...d.checks, { id: "E1", verdict: "met", reason: "German" }] },
    ),
  };

  it("writes the criteria a decision ticks into the reason, and swaps them when the decision changes", async () => {
    server("awaiting_review", EXCLUDING);
    const queue = await open();
    await userEvent.click(within(queue).getByText("Unsure paper"));
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    const reason = within(panel).getByLabelText("Reason");
    await userEvent.click(within(panel).getByRole("radio", { name: /Include/ }));
    expect(reason).toHaveValue("I1: Evaluates an LLM.");
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    expect(within(panel).getByRole("checkbox", { name: /E1/ })).toBeChecked(); // the agent's met exclusion
    expect(reason).toHaveValue("E1: Not in English.");
  });

  it("writes nothing of the agent's into the reason on a hidden calibration paper", async () => {
    server("awaiting_review", EXCLUDING);
    const queue = await open();
    await userEvent.click(within(queue).getByText("Calibration paper"));
    const panel = await screen.findByRole("region", { name: "Screening Calibration paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Exclude/ }));
    expect(within(panel).getByRole("checkbox", { name: /E1/ })).not.toBeChecked();
    expect(within(panel).getByLabelText("Reason")).toHaveValue("");
  });

  it("will not save a reason over the server's limit, and says why", async () => {
    const long = { ...SCREENED, criteria: [{ id: "I1", kind: "inclusion", text: "x".repeat(999) }, CRITERIA[1]] };
    server("awaiting_review", long);
    await open();
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Include/ }));
    expect(within(panel).getByRole("button", { name: "Save decision" })).toBeDisabled();
    expect(within(panel).getByText(/the limit is 1000/)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("checkbox", { name: /I1/ }));
    await userEvent.type(within(panel).getByLabelText("Reason"), "Fits.");
    expect(within(panel).getByRole("button", { name: "Save decision" })).toBeEnabled();
  });

  it("offers the miss-rate check once the agent has excluded papers on its own (H13-9b)", async () => {
    // nothing excluded by the agent alone: no panel
    server("awaiting_review", SCREENED);
    await open();
    expect(screen.queryByRole("region", { name: "Miss-rate check" })).not.toBeInTheDocument();
    cleanup();
    // p-due is excluded by the agent and no person has decided it
    const excluded = { ...SCREENED, decisions: [agent("p-cal", "include"), agent("p-due", "exclude"), agent("p-done", "include")], checks_due: [] };
    server("awaiting_review", excluded);
    await open();
    expect(await screen.findByRole("region", { name: "Miss-rate check" })).toHaveTextContent("The agent excluded 1 paper that no person has looked at.");
    cleanup();
    // while the agent is still screening, a sample would not count: no draw
    server("drafting", excluded);
    await open();
    const waiting = await screen.findByRole("region", { name: "Miss-rate check" });
    expect(within(waiting).getByRole("button", { name: "Draw a sample" })).toBeDisabled();
    expect(waiting).toHaveTextContent("Wait until the agent has finished screening");
    cleanup();
    // a sample was drawn: its paper opens in the queue from the panel
    const check = { by: "dana", draws: 1, sample: ["p-due"], population: 1, checked: [], misses: [], checkers: [], unchecked_excludes: 1, included: 2, found_unsure: 0, rate: null, rate_low: null, rate_high: null, recall: null, recall_low: null, recall_high: null, complete: false, remaining: ["p-due"] };
    server("awaiting_review", { ...excluded, miss_rate: check });
    await open();
    const panel = await screen.findByRole("region", { name: "Miss-rate check" });
    expect(panel).toHaveTextContent("0 of 1 sampled papers checked");
    await userEvent.click(within(panel).getByRole("button", { name: "Unsure paper" }));
    expect(await screen.findByRole("region", { name: "Screening Unsure paper" })).toBeInTheDocument();
  });

  it("lets a read-only member record nothing", async () => {
    server("awaiting_review", SCREENED);
    asReadOnlyMember();
    await open("rita");
    const panel = await screen.findByRole("region", { name: "Screening Unsure paper" });
    await userEvent.click(within(panel).getByRole("radio", { name: /Include/ }));
    await userEvent.type(within(panel).getByLabelText("Reason"), "fits");
    expect(within(panel).getByRole("button", { name: "Save decision" })).toBeDisabled();
    expect(within(panel).getByText(/read-only, so you cannot record decisions/)).toBeInTheDocument();
  });
});
