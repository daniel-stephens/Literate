import { CanWrite, OWN_MODEL_NEEDED, RunHeld } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ScreeningGuide from "./ScreeningGuide";

const CRITERIA = [
  { id: "I1", kind: "inclusion" as const, text: "Evaluates an LLM" },
  { id: "E1", kind: "exclusion" as const, text: "Not in English" },
];
const TITLES = new Map([
  ["p-1", "MDBench"],
  ["p-2", "A German survey"],
]);
const V1 = {
  version: 1,
  protocol_version: 1,
  by: "dana",
  rules: [{ id: "G1", criterion: "E1", text: "German papers are out.", from_papers: ["p-2"] }],
};
const V2 = {
  version: 2,
  protocol_version: 1,
  by: "guide-agent",
  rules: [
    { id: "G1", criterion: "I1", text: "Benchmarks count even without a new model.", from_papers: ["p-1"] },
    { id: "G2", criterion: "general", text: "Surveys are out.", from_papers: ["p-2"] },
  ],
};

type Call = { method: string; path: string; body: unknown };

function server(routes: Record<string, unknown>) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = `${method} ${path}`;
      const value = typeof routes[key] === "function" ? (routes[key] as () => unknown)() : routes[key];
      if (key in routes) return new Response(JSON.stringify(value), { status: 200 });
      return new Response(JSON.stringify({ detail: `unexpected ${key}` }), { status: 404 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

const GUIDE = "GET /projects/demo/screening/guide";
const NOTES = "GET /projects/demo/screening/notes";

function show(decided = 2) {
  render(<ScreeningGuide slug="demo" person="dana" titles={TITLES} criteria={CRITERIA} decided={decided} revision={0} />);
  return screen.getByRole("region", { name: "Your screening guide" });
}

describe("ScreeningGuide (H3-4c)", () => {
  it("shows the guide in force with criterion texts and the papers each rule came from", async () => {
    server({ [GUIDE]: { adopted: V1, versions: [1] }, [NOTES]: { notes: [] } });
    const panel = show();
    expect(await within(panel).findByRole("heading", { name: "Guide in force: v1" })).toBeInTheDocument();
    expect(within(panel).getByText("German papers are out.")).toBeInTheDocument();
    expect(within(panel).getByText("Not in English")).toBeInTheDocument();
    expect(within(panel).getByText("From: A German survey")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Adopt this guide" })).toBeNull();
  });

  it("says when there is no guide, and offers drafting only after a decision", async () => {
    server({ [GUIDE]: { adopted: null, versions: [] }, [NOTES]: { notes: [] } });
    const panel = show(0);
    expect(await within(panel).findByRole("heading", { name: "No guide yet" })).toBeInTheDocument();
    expect(within(panel).getByText(/Decide a few papers first/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Draft a guide/ })).toBeNull();
  });

  it("drafts a guide as a job, shows the unadopted draft and adopts it", async () => {
    let guide: unknown = { adopted: V1, versions: [1] };
    const calls = server({
      [GUIDE]: () => guide,
      [NOTES]: { notes: [] },
      "POST /projects/demo/screening/guide/draft": { job_id: "job-g" },
      "GET /projects/demo/jobs/job-g": () => {
        guide = { adopted: V1, versions: [1, 2] };
        return { job_id: "job-g", state: "done", result: {} };
      },
      "GET /projects/demo/screening/guide/2": V2,
      "POST /projects/demo/screening/guide/adopt": () => {
        guide = { adopted: V2, versions: [1, 2] };
        return V2;
      },
    });
    const panel = show();
    await userEvent.type(await within(panel).findByLabelText("Instructions for the guide agent"), "focus on I1");
    await userEvent.click(within(panel).getByRole("button", { name: "Draft a guide from my decisions (2)" }));
    const draft = await within(panel).findByRole("group", { name: "Guide v2, not adopted" }, { timeout: 4000 });
    expect(within(draft).getByText("by guide-agent, not adopted")).toBeInTheDocument();
    expect(within(draft).getByText("Benchmarks count even without a new model.")).toBeInTheDocument();
    expect(within(draft).getByText("General")).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/projects/demo/screening/guide/draft")?.body).toEqual({ request: "focus on I1" });
    await userEvent.click(within(draft).getByRole("button", { name: "Adopt this guide" }));
    expect(await within(panel).findByRole("heading", { name: "Guide in force: v2" })).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/projects/demo/screening/guide/adopt")?.body).toEqual({ by: "dana", version: 2 });
    await waitFor(() => expect(within(panel).queryByRole("group", { name: /not adopted/ })).toBeNull());
  });

  it("says why a draft failed and shows no unadopted version", async () => {
    server({
      [GUIDE]: { adopted: null, versions: [] },
      [NOTES]: { notes: [] },
      "POST /projects/demo/screening/guide/draft": { job_id: "job-f" },
      "GET /projects/demo/jobs/job-f": {
        job_id: "job-f",
        state: "done",
        result: { ok: false, stop_reason: "invalid_output", reason: "invalid_output: G1 cites no paper" },
      },
    });
    const panel = show();
    await userEvent.click(await within(panel).findByRole("button", { name: /Draft a guide from my decisions/ }));
    expect(await within(panel).findByRole("alert", {}, { timeout: 4000 })).toHaveTextContent("G1 cites no paper");
    expect(within(panel).queryByRole("group", { name: /not adopted/ })).toBeNull();
    expect(within(panel).getByRole("heading", { name: "No guide yet" })).toBeInTheDocument();
  });

  it("lists general notes and adds one", async () => {
    let notes = [{ text: "Surveys are out", by: "dana", time: "2026-11-24T10:00:00Z" }];
    const calls = server({
      [GUIDE]: { adopted: null, versions: [] },
      [NOTES]: () => ({ notes }),
      "POST /projects/demo/screening/notes": () => {
        notes = [...notes, { text: "Synthetic emails count", by: "dana", time: "2026-11-24T11:00:00Z" }];
        return { note: notes[1] };
      },
    });
    const panel = show();
    expect(await within(panel).findByText("Surveys are out")).toBeInTheDocument();
    expect(within(panel).getByText("2026-11-24", { selector: "time" })).toHaveAttribute("datetime", "2026-11-24T10:00:00Z");
    await userEvent.type(within(panel).getByLabelText("A note on the screening"), "Synthetic emails count");
    await userEvent.click(within(panel).getByRole("button", { name: "Add note" }));
    expect(await within(panel).findByText("Synthetic emails count")).toBeInTheDocument();
    expect(within(panel).getByLabelText("A note on the screening")).toHaveValue("");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ by: "dana", text: "Synthetic emails count" });
  });

  it("lets a read-only member neither adopt nor add a note", async () => {
    server({ [GUIDE]: { adopted: null, versions: [2] }, [NOTES]: { notes: [] }, "GET /projects/demo/screening/guide/2": V2 });
    render(
      <CanWrite.Provider value={false}>
        <ScreeningGuide slug="demo" person="rita" titles={TITLES} criteria={CRITERIA} decided={2} revision={0} />
      </CanWrite.Provider>,
    );
    const panel = screen.getByRole("region", { name: "Your screening guide" });
    expect(await within(panel).findByRole("button", { name: "Adopt this guide" })).toBeDisabled();
    expect(within(panel).getByText("Your role in this review is read-only, so you cannot adopt it.")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Add note" })).toBeDisabled();
  });

  it("counts the overturns since the latest guide and prompts a draft at the batch (H3-7b)", async () => {
    server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 5, batch: 5, stale: 0 },
    });
    const panel = show();
    expect(await within(panel).findByText(/You overturned the agent on 5 papers since the latest guide/)).toBeInTheDocument();
    expect(within(panel).getByText(/Draft a new guide below/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Re-screen/ })).toBeNull();
  });

  it("mentions fewer overturns without the prompt", async () => {
    server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 2, batch: 5, stale: 0 },
    });
    const panel = show();
    expect(await within(panel).findByText(/You overturned the agent on 2 papers/)).toBeInTheDocument();
    expect(within(panel).queryByText(/Draft a new guide below/)).toBeNull();
  });

  it("re-screens the agent's stale decisions with the adopted guide as a job", async () => {
    let stale = 7;
    const calls = server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": () => ({ overturns: [], since_guide: 0, batch: 5, stale }),
      "POST /projects/demo/screening/rescreen": { job_id: "job-s" },
      "GET /projects/demo/jobs/job-s": () => {
        stale = 0;
        return { job_id: "job-s", state: "done", result: { ok: true } };
      },
    });
    const onChanged = vi.fn();
    render(
      <ScreeningGuide slug="demo" person="dana" titles={TITLES} criteria={CRITERIA} decided={2} revision={0} onChanged={onChanged} />,
    );
    const panel = screen.getByRole("region", { name: "Your screening guide" });
    const button = await within(panel).findByRole("button", { name: "Re-screen with guide v1 (7 papers)" });
    expect(within(panel).getByText(/Papers you decided are never screened again/)).toBeInTheDocument();
    await userEvent.click(button);
    await waitFor(() => expect(onChanged).toHaveBeenCalled(), { timeout: 4000 });
    expect(calls.find((c) => c.path === "/projects/demo/screening/rescreen")?.body).toEqual({ by: "dana" });
    await waitFor(() => expect(within(panel).queryByRole("button", { name: /Re-screen/ })).toBeNull());
  });

  it("shows why a re-screen failed and offers it again", async () => {
    server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 0, batch: 5, stale: 3 },
      "POST /projects/demo/screening/rescreen": { job_id: "job-f" },
      "GET /projects/demo/jobs/job-f": {
        job_id: "job-f",
        state: "done",
        result: { ok: false, stop_reason: "budget", reason: "budget: no budget left for screening" },
      },
    });
    const panel = show();
    await userEvent.click(await within(panel).findByRole("button", { name: "Re-screen with guide v1 (3 papers)" }));
    expect(await within(panel).findByRole("alert", {}, { timeout: 4000 })).toHaveTextContent("no budget left");
    expect(await within(panel).findByRole("button", { name: "Re-screen with guide v1 (3 papers)" })).toBeEnabled();
  });

  it("disables the other actions while a re-screen runs", async () => {
    server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 0, batch: 5, stale: 1 },
      "POST /projects/demo/screening/rescreen": { job_id: "job-r" },
      "GET /projects/demo/jobs/job-r": { job_id: "job-r", state: "running" },
    });
    const panel = show();
    await userEvent.click(await within(panel).findByRole("button", { name: "Re-screen with guide v1 (1 paper)" }));
    expect(await within(panel).findByText("The filter agent is screening 1 paper again with guide v1…")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: /Draft a guide from my decisions/ })).toBeDisabled();
    await userEvent.type(within(panel).getByLabelText("A note on the screening"), "x");
    expect(within(panel).getByRole("button", { name: "Add note" })).toBeDisabled();
  });

  it("holds the re-screen and the guide draft, with the reason, and leaves notes open, without a model connection (#995)", async () => {
    const calls = server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 0, batch: 5, stale: 1 },
    });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <ScreeningGuide slug="demo" person="dana" titles={TITLES} criteria={CRITERIA} decided={2} revision={0} />
      </RunHeld.Provider>,
    );
    const panel = screen.getByRole("region", { name: "Your screening guide" });
    const rescreen = await within(panel).findByRole("button", { name: "Re-screen with guide v1 (1 paper)" });
    const draft = within(panel).getByRole("button", { name: "Draft a guide from my decisions (2)" });
    for (const button of [rescreen, draft]) {
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute("title", OWN_MODEL_NEEDED);
    }
    await userEvent.type(within(panel).getByLabelText("A note on the screening"), "x");
    expect(within(panel).getByRole("button", { name: "Add note" })).toBeEnabled(); // calls no model
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it("offers no re-screen once the screening is approved, and warns of the reopen in review", async () => {
    const routes = {
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 1, batch: 5, stale: 2 },
    };
    server(routes);
    const { unmount } = render(
      <ScreeningGuide slug="demo" person="dana" titles={TITLES} criteria={CRITERIA} decided={2} revision={0} stageStatus="approved" />,
    );
    const approved = screen.getByRole("region", { name: "Your screening guide" });
    await within(approved).findByText(/You overturned the agent on 1 paper since the latest guide/);
    expect(within(approved).queryByRole("button", { name: /Re-screen/ })).toBeNull();
    unmount();
    render(
      <ScreeningGuide slug="demo" person="dana" titles={TITLES} criteria={CRITERIA} decided={2} revision={0} stageStatus="awaiting_review" />,
    );
    const review = screen.getByRole("region", { name: "Your screening guide" });
    expect(await within(review).findByText(/This reopens the screening you submitted for review/)).toBeInTheDocument();
  });

  it("says so far when there is no guide yet", async () => {
    server({
      [GUIDE]: { adopted: null, versions: [] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 3, batch: 5, stale: 0 },
    });
    const panel = show();
    expect(await within(panel).findByText(/You overturned the agent on 3 papers so far/)).toBeInTheDocument();
  });
});

describe("ScreeningGuide while a guide is drafted (H5-6 review)", () => {
  it("holds Re-screen while the guide agent is drafting", async () => {
    server({
      [GUIDE]: { adopted: V1, versions: [1] },
      [NOTES]: { notes: [] },
      "GET /projects/demo/screening/overturns": { overturns: [], since_guide: 0, batch: 5, stale: 2 },
      "POST /projects/demo/screening/guide/draft": { job_id: "job-d" },
      "GET /projects/demo/jobs/job-d": { job_id: "job-d", state: "running" },
    });
    const panel = show();
    const rescreen = await within(panel).findByRole("button", { name: "Re-screen with guide v1 (2 papers)" });
    expect(rescreen).toBeEnabled();
    await userEvent.click(within(panel).getByRole("button", { name: /Draft a guide from my decisions/ }));
    expect(await within(panel).findByText("The guide agent is reading your decisions and notes…")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Re-screen with guide v1 (2 papers)" })).toBeDisabled();
  });
});
