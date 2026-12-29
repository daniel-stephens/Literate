import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import LearningRounds from "./LearningRounds";
import type { RoundsView } from "../../api";
import { OWN_MODEL_NEEDED, RunHeld } from "../../access";

const TITLES = new Map([
  ["p-1", "MDBench"],
  ["p-2", "EnronQA"],
  ["p-3", "A German survey"],
  ["p-4", "WHODUNIT"],
]);

const START: RoundsView = {
  rounds: [],
  sample: ["p-1", "p-2"],
  labelled: ["p-1", "p-2"],
  size: 4,
  can_start: true,
  classic: false,
  why_not: null,
  waiting: null,
  disagreements: [],
};

const AFTER: RoundsView = {
  rounds: [{ round: 2, guide_version: 1, tried: 2, picked: ["p-3", "p-4"], time: "2026-11-24T12:00:00Z" }],
  sample: ["p-1", "p-2", "p-3", "p-4"],
  labelled: ["p-1", "p-2", "p-3"],
  size: 4,
  can_start: false,
  classic: false,
  why_not: "label the 1 chosen papers first (p-4); the next round learns from your labels",
  waiting: "learning rounds: 4 of 4 calibration papers chosen",
  disagreements: [{ paper_id: "p-3", round: 2, guide_version: 1, agent: "unsure", human: "exclude", reason: "German" }],
};

function server(routes: Record<string, unknown>) {
  const calls: { method: string; path: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path });
      const key = `${method} ${path}`;
      const value = typeof routes[key] === "function" ? (routes[key] as () => unknown)() : routes[key];
      if (key in routes) return new Response(JSON.stringify(value), { status: 200 });
      return new Response(JSON.stringify({ detail: `unexpected ${key}` }), { status: 404 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

const ROUNDS = "GET /projects/demo/screening/rounds";

function show(onOpen = vi.fn()) {
  // as the Filter page does: a finished round reloads the page, which changes ``revision``
  let revision = 0;
  const onChanged = vi.fn(() => {
    revision += 1;
    rerender(<LearningRounds slug="demo" titles={TITLES} revision={revision} onOpen={onOpen} onChanged={onChanged} />);
  });
  const { rerender } = render(
    <LearningRounds slug="demo" titles={TITLES} revision={revision} onOpen={onOpen} onChanged={onChanged} />,
  );
  return { onOpen, onChanged };
}

describe("LearningRounds (H3-5c)", () => {
  it("starts a round as a job, then lists the papers to label and the disagreements", async () => {
    let view: RoundsView = START;
    const calls = server({
      [ROUNDS]: () => view,
      "POST /projects/demo/screening/rounds": { job_id: "job-r" },
      "GET /projects/demo/jobs/job-r": () => {
        view = AFTER;
        return { job_id: "job-r", state: "done", result: { ok: true, round: 2 } };
      },
    });
    const { onOpen, onChanged } = show();
    const panel = await screen.findByRole("region", { name: "Learning rounds" });
    expect(within(panel).getByText(/calibration papers chosen, 2 labelled · round 1/)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Start the next round" }));
    expect(await within(panel).findByRole("heading", { name: "Label these next" }, { timeout: 4000 })).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalled();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/projects/demo/screening/rounds"]);
    expect(within(panel).getByText(/calibration papers chosen, 3 labelled · round 2/)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "WHODUNIT" }));
    expect(onOpen).toHaveBeenCalledWith("p-4");
    expect(within(panel).getByRole("button", { name: "Start the next round" })).toBeDisabled();
    expect(within(panel).getByText(/label the 1 chosen papers first/)).toBeInTheDocument();
    expect(within(panel).getByText(/Screening waits: learning rounds: 4 of 4/)).toBeInTheDocument();
    const missed = within(panel).getByRole("heading", { name: "Where the agent decided differently" }).parentElement!;
    expect(within(missed).getByText(/round 2, guide v1: the agent said unsure, you decided exclude/)).toBeInTheDocument();
  });

  it("holds the next round, with the reason, without a model connection (#995)", async () => {
    const calls = server({ [ROUNDS]: START });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <LearningRounds slug="demo" titles={TITLES} revision={0} onOpen={vi.fn()} onChanged={vi.fn()} />
      </RunHeld.Provider>,
    );
    const panel = await screen.findByRole("region", { name: "Learning rounds" });
    const start = within(panel).getByRole("button", { name: "Start the next round" });
    expect(start).toBeDisabled();
    expect(start).toHaveAttribute("title", OWN_MODEL_NEEDED);
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it("shows why a round stopped", async () => {
    server({
      [ROUNDS]: START,
      "POST /projects/demo/screening/rounds": { job_id: "job-x" },
      "GET /projects/demo/jobs/job-x": { job_id: "job-x", state: "done", result: { ok: false, reason: "the round stopped: connection reset" } },
    });
    show();
    const panel = await screen.findByRole("region", { name: "Learning rounds" });
    await userEvent.click(within(panel).getByRole("button", { name: "Start the next round" }));
    expect(await within(panel).findByRole("alert", {}, { timeout: 4000 })).toHaveTextContent("connection reset");
  });

  it("says rounds are not in use once the classic calibration is labelled", async () => {
    server({
      [ROUNDS]: { ...START, can_start: false, classic: true, why_not: "screen the library next" },
    });
    show();
    const panel = await screen.findByRole("region", { name: "Learning rounds" });
    expect(within(panel).getByText(/Rounds are not in use/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Start the next round" })).toBeNull();
  });
});
