import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import CriteriaTrial, { summary } from "./CriteriaTrial";
import type { TrialView } from "../../api";
import { OWN_MODEL_NEEDED, RunHeld } from "../../access";

const CRITERIA = [
  { id: "I1", text: "Evaluates an LLM" },
  { id: "I2", text: "Studies that do not include a who-was-told ledger" },
  { id: "E1", text: "Not in English" },
];

const TRIAL: TrialView = {
  current: true,
  trial: {
    protocol_version: 2,
    stopped: null,
    cost_usd: 0.002,
    rows: [
      { paper_id: "p-1", title: "MDBench", decision: "include", criterion: "I1", reason: "A benchmark of LLMs." },
      { paper_id: "p-2", title: "Who Knew What", decision: "exclude", criterion: "I2", reason: "It has a who-was-told ledger." },
      { paper_id: "p-3", title: "A scanned paper", decision: null, criterion: null, reason: "not judged: invalid_output: schema" },
    ],
  },
};

type Call = { method: string; path: string };

function server(routes: Record<string, unknown>) {
  const calls: Call[] = [];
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

const TRIAL_PATH = "/projects/demo/checkpoints/scoping/criteria-trial";

function show(papers = 3, version = 2) {
  render(<CriteriaTrial slug="demo" papers={papers} version={version} criteria={CRITERIA} revision={0} />);
  return screen.getByRole("region", { name: "Try the criteria on your papers" });
}

describe("CriteriaTrial (H7-2b)", () => {
  it("runs the trial as a job and lists excluded and unsure papers first, with the criterion's text", async () => {
    let latest: TrialView | null = null;
    const calls = server({
      [`GET ${TRIAL_PATH}`]: () => latest,
      [`POST ${TRIAL_PATH}`]: { job_id: "job-t" },
      "GET /projects/demo/jobs/job-t": () => {
        latest = TRIAL;
        return { job_id: "job-t", state: "done", result: {} };
      },
    });
    const panel = show();
    await userEvent.click(await within(panel).findByRole("button", { name: "Try the criteria on 3 papers" }));
    expect(await within(panel).findByText(
        "1 of 3 papers would be excluded or left unsure, and 1 could not be judged. Check these before you approve.",
        {},
        { timeout: 4000 }, // the job is polled after a second
      )).toBeInTheDocument();
    const items = within(panel).getAllByRole("listitem").filter((li) => li.parentElement?.classList.contains("trial-rows"));
    expect(items.map((li) => li.querySelector("strong")?.textContent)).toEqual(["Who Knew What", "A scanned paper", "MDBench"]);
    expect(within(items[0]).getByText("Exclude")).toBeInTheDocument();
    expect(within(items[0]).getByText("Studies that do not include a who-was-told ledger")).toBeInTheDocument();
    expect(within(items[0]).getByText("It has a who-was-told ledger.")).toBeInTheDocument();
    expect(within(items[1]).getByText("Not judged")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual([TRIAL_PATH]);
    expect(within(panel).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("holds the trial, with the reason, without a model connection (#995)", async () => {
    const calls = server({ [`GET ${TRIAL_PATH}`]: null });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <CriteriaTrial slug="demo" papers={3} version={2} criteria={CRITERIA} revision={0} />
      </RunHeld.Provider>,
    );
    const start = await screen.findByRole("button", { name: "Try the criteria on 3 papers" });
    expect(start).toBeDisabled();
    expect(start).toHaveAttribute("title", OWN_MODEL_NEEDED);
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
  });

  it("marks a trial of an older draft and offers to try again", async () => {
    server({ [`GET ${TRIAL_PATH}`]: { ...TRIAL, current: false } });
    const panel = show(3, 3);
    expect(await within(panel).findByText(/These results tried protocol v2; the draft is now v3/)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it("shows only the criterion ids for a trial of an older draft", async () => {
    server({ [`GET ${TRIAL_PATH}`]: { ...TRIAL, current: false } });
    const panel = show(3, 3);
    await within(panel).findByText(/These results tried protocol v2/);
    expect(within(panel).getByText("I2")).toBeInTheDocument();
    expect(within(panel).queryByText(/who-was-told ledger"?$/)).toBeNull();
    expect(within(panel).queryByText("Studies that do not include a who-was-told ledger")).toBeNull();
  });

  it("asks for papers first when the library is empty", async () => {
    const calls = server({ [`GET ${TRIAL_PATH}`]: null });
    const panel = show(0);
    expect(within(panel).getByText("Upload your papers under Sources to try the criteria on them.")).toBeInTheDocument();
    expect(within(panel).queryByRole("button")).not.toBeInTheDocument();
    await waitFor(() => expect(calls.length).toBe(1));
  });

  it("words the summary for each case", () => {
    expect(summary(3, 0, 0)).toBe("All 3 papers would be included.");
    expect(summary(1, 0, 0)).toBe("The paper would be included.");
    expect(summary(1, 1, 0)).toBe("The paper would be excluded or left unsure. Check it before you approve.");
    expect(summary(4, 2, 0)).toBe("2 of 4 papers would be excluded or left unsure. Check these before you approve.");
    expect(summary(4, 0, 1)).toBe("1 of 4 papers could not be judged. Check it before you approve.");
    expect(summary(4, 1, 2)).toBe(
      "1 of 4 papers would be excluded or left unsure, and 2 could not be judged. Check these before you approve.",
    );
  });

  it("says when every paper would be included, and caps the count at ten", async () => {
    server({
      [`GET ${TRIAL_PATH}`]: { ...TRIAL, trial: { ...TRIAL.trial, rows: [TRIAL.trial.rows[0]] } },
    });
    const panel = show(14);
    expect(await within(panel).findByText("The paper would be included.")).toBeInTheDocument();
    expect(within(panel).getByText(/screens 10 of your papers/)).toBeInTheDocument();
  });
});
