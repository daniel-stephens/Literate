import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import StageProgress, { progressCheckpoint, progressLine } from "./StageProgress";
import type { StageProgressFact } from "./api";

const SYSTEMATIC = [
  "project",
  "scoping",
  "gather.upload",
  "gather.search",
  "gather.snowball",
  "filter",
  "filter.fulltext",
  "review",
  "appraisal",
  "synthesis",
  "done",
];
const SCOPING = SYSTEMATIC.filter((c) => c !== "filter.fulltext" && c !== "appraisal");

function fact(overrides: Partial<StageProgressFact> = {}): StageProgressFact {
  return { checkpoint: "filter", unit: "papers", done: 12, total: 40, what: "screened", ...overrides };
}

let asked: string[] = [];

/** Answer every progress read with `answer()`'s current value (a fact, `null`, or a status). */
function mockProgress(answer: () => StageProgressFact | null | number) {
  asked = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      asked.push(url);
      const found = answer();
      if (typeof found === "number") return new Response(JSON.stringify({ detail: "no" }), { status: found });
      return new Response(JSON.stringify({ progress: found }), { status: 200 });
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("the progress bar of a stage page (H13-3b)", () => {
  it("says how many papers are done and left, on a named progressbar", async () => {
    mockProgress(() => fact());
    render(<StageProgress slug="demo" stage="filter" checkpoint="filter" checkpoints={SCOPING} revision={0} />);
    const bar = await screen.findByRole("progressbar", { name: "Papers screened" });
    expect(bar).toHaveAttribute("aria-valuenow", "12");
    expect(bar).toHaveAttribute("aria-valuemax", "40");
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuetext", "12 of 40 papers screened · 28 left");
    expect(screen.getByText("12 of 40 papers screened · 28 left")).toBeInTheDocument();
    expect(bar.firstElementChild).toHaveStyle({ width: "30%" });
    expect(asked).toEqual(["/api/projects/demo/progress/filter"]);
  });

  it("says all are done when none are left, and names studies as studies", () => {
    expect(progressLine(fact({ done: 40 }))).toBe("All 40 papers screened");
    expect(progressLine(fact({ unit: "studies", done: 1, total: 3, what: "appraised" }))).toBe(
      "1 of 3 studies appraised · 2 left",
    );
    expect(progressLine(fact({ unit: "studies", done: 1, total: 1, what: "appraised" }))).toBe(
      "1 of 1 study appraised",
    );
    expect(progressLine(fact({ done: 0, total: 1 }))).toBe("0 of 1 paper screened · 1 left");
    // Gather's wording, as the server sends it (review of #706, R1-2)
    const gather = fact({ checkpoint: "gather.upload", what: "read" });
    expect(progressLine(gather)).toBe("12 of 40 papers read · 28 left");
    expect(progressLine({ ...gather, done: 40 })).toBe("All 40 papers read");
    expect(progressLine({ ...gather, done: 1, total: 1 })).toBe("1 of 1 paper read");
  });

  it("names the bar after the unit and what is counted", async () => {
    mockProgress(() => fact({ checkpoint: "appraisal", unit: "studies", done: 2, total: 2, what: "appraised" }));
    render(
      <StageProgress slug="demo" stage="appraisal" checkpoint="appraisal" checkpoints={SYSTEMATIC} revision={0} />,
    );
    const bar = await screen.findByRole("progressbar", { name: "Studies appraised" });
    expect(bar).toHaveAttribute("aria-valuetext", "All 2 studies appraised");
    expect(bar.firstElementChild).toHaveStyle({ width: "100%" });
  });

  it.each([
    ["a stage with no per-paper work", () => null],
    ["an empty library", () => fact({ done: 0, total: 0 })],
    ["a route that fails", () => 404],
    ["an answer for another checkpoint", () => fact({ checkpoint: "review" })],
  ])("shows nothing for %s", async (_name, answer) => {
    mockProgress(answer as () => StageProgressFact | null | number);
    const { container } = render(
      <StageProgress slug="demo" stage="filter" checkpoint="filter" checkpoints={SCOPING} revision={0} />,
    );
    await waitFor(() => expect(asked).toHaveLength(1));
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("reads again when the project records something, keeping the bar meanwhile", async () => {
    let done = 3;
    mockProgress(() => fact({ done, total: 10 }));
    const props = { slug: "demo", stage: "filter", checkpoint: "filter", checkpoints: SCOPING };
    const { rerender } = render(<StageProgress {...props} revision={0} />);
    expect(await screen.findByText("3 of 10 papers screened · 7 left")).toBeInTheDocument();
    done = 4; // the agent finished a paper: the stage view's counter moves on its agent.run event
    rerender(<StageProgress {...props} revision={1} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "3"); // not blank meanwhile
    expect(await screen.findByText("4 of 10 papers screened · 6 left")).toBeInTheDocument();
    expect(asked).toHaveLength(2);
  });

  it("asks for the current checkpoint on its own stage, else the stage's last one", () => {
    expect(progressCheckpoint("gather", "gather.search", SYSTEMATIC)).toBe("gather.search");
    expect(progressCheckpoint("filter", "filter", SYSTEMATIC)).toBe("filter");
    // looked back at from a later stage
    expect(progressCheckpoint("filter", "review", SYSTEMATIC)).toBe("filter.fulltext");
    expect(progressCheckpoint("filter", "review", SCOPING)).toBe("filter");
    expect(progressCheckpoint("gather", "review", SCOPING)).toBe("gather.snowball");
    // a stage the review's type does not have, and a status without its checkpoints
    expect(progressCheckpoint("appraisal", "review", SCOPING)).toBeNull();
    expect(progressCheckpoint("review", "filter", undefined)).toBe("review");
    // a finished review asks nothing (review of #706, R1-3)
    expect(progressCheckpoint("done", "done", SCOPING)).toBeNull();
  });

  it("asks nothing for a stage the review does not have", async () => {
    mockProgress(() => fact());
    const { container } = render(
      <StageProgress slug="demo" stage="appraisal" checkpoint="review" checkpoints={SCOPING} revision={0} />,
    );
    await Promise.resolve();
    expect(asked).toEqual([]);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("overlapping reads of the bar (#890)", () => {
  it("shows an answer that comes while a later read runs, and not one that comes after a later answer", async () => {
    const held: { done: number; answer: () => void }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            const done = [5, 9, 20, 15][held.length];
            held.push({ done, answer: () => resolve(new Response(JSON.stringify({ progress: fact({ done }) }))) });
          }),
      ),
    );
    const props = { slug: "demo", stage: "filter", checkpoint: "filter", checkpoints: SCOPING };
    const { rerender } = render(<StageProgress {...props} revision={0} />);
    rerender(<StageProgress {...props} revision={1} />); // a run's event: a second read starts
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0].answer()); // the first answers while the second still runs
    expect(await screen.findByText("5 of 40 papers screened · 35 left")).toBeInTheDocument();
    await act(async () => held[1].answer());
    expect(await screen.findByText("9 of 40 papers screened · 31 left")).toBeInTheDocument();
    rerender(<StageProgress {...props} revision={2} />);
    rerender(<StageProgress {...props} revision={3} />);
    await waitFor(() => expect(held).toHaveLength(4));
    await act(async () => held[3].answer()); // the later read answers first: 15 done
    expect(await screen.findByText("15 of 40 papers screened · 25 left")).toBeInTheDocument();
    await act(async () => held[2].answer()); // the earlier one, with 20, comes after it: not shown
    expect(screen.getByText("15 of 40 papers screened · 25 left")).toBeInTheDocument();
  });
});
