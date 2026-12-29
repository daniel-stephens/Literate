import { CanWrite, OWN_MODEL_NEEDED, RunHeld } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import GapAnalysis from "./GapAnalysis";
import type { GapsView } from "../../api";

const ANALYSIS: NonNullable<GapsView["analysis"]> = {
  version: 2,
  protocol_version: 1,
  library_size: 40,
  notes: "A library strong on benchmarks.",
  gaps: [
    { id: "G1", kind: "period", missing: "Work after 2024.", why: "The question asks about current models.", evidence: "2 of 40 papers are from 2025.", terms: ["2025", "frontier models"], decision: null },
    { id: "G2", kind: "population", missing: "Languages other than English.", why: "The protocol does not restrict language.", evidence: "None of 40.", terms: [], decision: { gap: "G2", decision: "dismissed", by: "sam", note: "Out of scope." } },
  ],
};

type Call = { method: string; path: string; body: unknown };

function server(routes: Record<string, unknown | (() => unknown)>) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = `${method} ${path}`;
      if (key in routes) {
        const found = routes[key];
        return new Response(JSON.stringify(typeof found === "function" ? (found as () => unknown)() : found), { status: 200 });
      }
      return new Response(JSON.stringify({ detail: `refused: ${key}` }), { status: 409 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

const show = (papers: number) => render(<GapAnalysis slug="demo" person="dana" papers={papers} />);
const panel = () => screen.findByRole("region", { name: "Gap analysis" });

describe("GapAnalysis (H13-2b)", () => {
  it("is absent with an empty library and asks nothing of the server", () => {
    const calls = server({});
    show(0);
    expect(screen.queryByRole("region", { name: "Gap analysis" })).toBeNull();
    expect(calls).toEqual([]);
  });

  it("explains the analysis and runs it as a job, then shows what it found", async () => {
    let done = false;
    const calls = server({
      "GET /projects/demo/gaps": () => (done ? { analysis: ANALYSIS, library_now: 40 } : { analysis: null }),
      "POST /projects/demo/gaps/run": { job_id: "job-g" },
      "GET /projects/demo/jobs/job-g": () => {
        done = true;
        return { job_id: "job-g", state: "done", result: { ok: true, gaps: 2 } };
      },
    });
    show(40);
    const region = await panel();
    expect(region).toHaveTextContent("It is not shown your brief, your chat, your notes or your decisions");
    expect(region).toHaveTextContent("This is optional.");
    await userEvent.dblClick(within(region).getByRole("button", { name: "Run the gap analysis" }));
    // a double click starts one run, not two
    expect(calls.filter((c) => c.method === "POST")).toEqual([{ method: "POST", path: "/projects/demo/gaps/run", body: {} }]);
    expect(await within(region).findByText("Work after 2024.", undefined, { timeout: 3000 })).toBeInTheDocument();
  });

  it("holds the run, with the reason, without a model connection (#995)", async () => {
    const calls = server({ "GET /projects/demo/gaps": { analysis: null } });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <GapAnalysis slug="demo" person="dana" papers={40} />
      </RunHeld.Provider>,
    );
    const run = within(await panel()).getByRole("button", { name: "Run the gap analysis" });
    expect(run).toBeDisabled();
    expect(run).toHaveAttribute("title", OWN_MODEL_NEEDED);
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it("offers a read-only member no run, and shows why a run failed", async () => {
    server({
      "GET /projects/demo/gaps": { analysis: null },
      "POST /projects/demo/gaps/run": { job_id: "job-g" },
      "GET /projects/demo/jobs/job-g": { job_id: "job-g", state: "done", result: { ok: false, reason: "invalid_output: no gaps field" } },
    });
    const readOnly = render(
      <CanWrite.Provider value={false}>
        <GapAnalysis slug="demo" person="rita" papers={3} />
      </CanWrite.Provider>,
    );
    expect(within(await panel()).getByRole("button", { name: "Run the gap analysis" })).toBeDisabled();
    readOnly.unmount();
    show(3);
    const region = await panel();
    await userEvent.click(within(region).getByRole("button", { name: "Run the gap analysis" }));
    expect(await within(region).findByRole("alert", undefined, { timeout: 3000 })).toHaveTextContent("The run stopped: invalid_output: no gaps field");
  });

  it("shows each gap with its kind, evidence, terms and the standing decision", async () => {
    server({ "GET /projects/demo/gaps": { analysis: ANALYSIS, library_now: 40 } });
    show(40);
    const region = await panel();
    const first = await within(region).findByRole("listitem", { name: "Gap G1" });
    expect(first).toHaveTextContent("A period Work after 2024.");
    expect(first).toHaveTextContent("The question asks about current models.");
    expect(first).toHaveTextContent("In the library: 2 of 40 papers are from 2025.");
    expect(first).toHaveTextContent("Terms: 2025 · frontier models");
    expect(first).not.toHaveTextContent(/Accepted|Dismissed by/);
    const second = within(region).getByRole("listitem", { name: "Gap G2" });
    expect(second).toHaveTextContent("A population or setting Languages other than English.");
    expect(second).toHaveTextContent("Dismissed by sam: Out of scope.");
    expect(second).not.toHaveTextContent("Terms:");
    expect(within(second).getByRole("button", { name: "Dismiss G2" })).toBeDisabled(); // already so
    expect(within(second).getByRole("button", { name: "Accept G2" })).toBeEnabled(); // may change
    expect(region).toHaveTextContent("The gap agent read the protocol and 40 papers, without your own view of the library.");
    expect(region).toHaveTextContent("A library strong on benchmarks.");
    expect(within(region).queryByRole("status")).toBeNull(); // the library is as the analysis read it
  });

  it("sends an accept with its note and shows the decision the server then gives", async () => {
    let decided = false;
    const accepted = { gap: "G1", decision: "accepted", by: "dana", note: "We will search 2025." };
    const calls = server({
      "GET /projects/demo/gaps": () => ({ analysis: { ...ANALYSIS, gaps: [{ ...ANALYSIS.gaps[0], decision: decided ? accepted : null }, ANALYSIS.gaps[1]] }, library_now: 40 }),
      "POST /projects/demo/gaps/decide": () => {
        decided = true;
        return accepted;
      },
    });
    show(40);
    const region = await panel();
    const first = await within(region).findByRole("listitem", { name: "Gap G1" });
    await userEvent.type(within(first).getByLabelText("Note on G1"), " We will search 2025. ");
    await userEvent.click(within(first).getByRole("button", { name: "Accept G1" }));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ by: "dana", version: 2, gap: "G1", decision: "accepted", note: "We will search 2025." });
    await waitFor(() => expect(within(region).getByRole("listitem", { name: "Gap G1" })).toHaveTextContent("Accepted by dana: We will search 2025."));
    expect(within(region).getByLabelText("Note on G1")).toHaveValue("");
  });

  it("clears a failed load's error on the next load that works (H14-2b)", async () => {
    const routes: Record<string, unknown> = {};
    server(routes);
    const { rerender } = show(40);
    const region = await panel();
    expect(await within(region).findByRole("alert")).toHaveTextContent("refused: GET /projects/demo/gaps");
    routes["GET /projects/demo/gaps"] = { analysis: ANALYSIS, library_now: 41 };
    rerender(<GapAnalysis slug="demo" person="dana" papers={41} />); // the library grew: loaded again
    expect(await within(region).findByRole("listitem", { name: "Gap G1" })).toBeInTheDocument();
    expect(within(region).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the gaps on screen while it loads again after a decision (H14-2b)", async () => {
    let release: () => void = () => {};
    let gets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
        if (init?.method === "POST") return ok({ gap: "G1", decision: "accepted", by: "dana", note: null });
        gets += 1;
        if (gets > 1) await new Promise<void>((resolve) => (release = resolve)); // the reload is held open
        return ok({ analysis: ANALYSIS, library_now: 40 });
      }),
    );
    show(40);
    const region = await panel();
    await userEvent.click(await within(region).findByRole("button", { name: "Accept G1" }));
    await waitFor(() => expect(gets).toBe(2));
    expect(within(region).getByRole("listitem", { name: "Gap G1" })).toBeInTheDocument();
    expect(within(region).getByRole("listitem", { name: "Gap G2" })).toBeInTheDocument();
    release();
    await waitFor(() => expect(within(region).getByRole("button", { name: "Accept G1" })).toBeEnabled());
  });

  it("shows a refused decision", async () => {
    server({ "GET /projects/demo/gaps": { analysis: ANALYSIS, library_now: 40 } });
    show(40);
    const region = await panel();
    await userEvent.click(await within(region).findByRole("button", { name: "Accept G1" }));
    expect(await within(region).findByRole("alert")).toHaveTextContent("refused: POST /projects/demo/gaps/decide");
  });

  it("says when the library has changed since, and when the agent named no gap", async () => {
    server({ "GET /projects/demo/gaps": { analysis: { ...ANALYSIS, gaps: [], notes: null }, library_now: 55 } });
    show(55);
    const region = await panel();
    expect(await within(region).findByRole("status")).toHaveTextContent("The library now has 55 papers: this analysis read 40. Run it again to read the library as it is.");
    expect(region).toHaveTextContent("The agent named no gap: it found the library covers the protocol.");
    expect(within(region).getByRole("button", { name: "Run again" })).toBeEnabled();
  });

  it("holds Run again too, with the reason, without a model connection (#995)", async () => {
    server({ "GET /projects/demo/gaps": { analysis: { ...ANALYSIS, gaps: [], notes: null }, library_now: 55 } });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <GapAnalysis slug="demo" person="dana" papers={55} />
      </RunHeld.Provider>,
    );
    const again = await within(await panel()).findByRole("button", { name: "Run again" });
    expect(again).toBeDisabled();
    expect(again).toHaveAttribute("title", OWN_MODEL_NEEDED);
  });

  it("says when the latest analysis cannot be read, and still offers to run it", async () => {
    server({ "GET /projects/demo/gaps": { analysis: null, error: "invalid gap analysis: not YAML" } });
    show(4);
    const region = await panel();
    expect(await within(region).findByRole("alert")).toHaveTextContent("The latest gap analysis cannot be read: invalid gap analysis: not YAML");
    expect(within(region).getByRole("button", { name: "Run the gap analysis" })).toBeEnabled();
  });
});
