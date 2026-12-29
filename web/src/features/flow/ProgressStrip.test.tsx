import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowIds, ReviewFlow } from "../../api";
import ProgressStrip, { isFlow, shortLine, stripSteps } from "./ProgressStrip";

const ids = (count: number, prefix = "p"): FlowIds => ({ count, ids: Array.from({ length: count }, (_, i) => `${prefix}-${i + 1}`) });
const SYSTEMATIC = ["project", "scoping", "gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis", "done"];
const SCOPING = ["project", "scoping", "gather.upload", "filter", "review", "synthesis", "done"];

/** A systematic review at Review: 248 papers, 61 sought, 19 included, 12 of 19 checked. */
const AT_REVIEW: ReviewFlow = {
  library: ids(248),
  duplicates_removed: 12,
  title_abstract: { screened: ids(248), excluded: ids(187), left: ids(0) },
  full_text: { sought: ids(61), not_retrieved: ids(4), read: ids(57), excluded: [{ reason: "E1", text: "No LLM", count: 38, ids: ids(38).ids }], left: ids(0) },
  included: ids(19),
  review: { papers: 19, answered: ids(19), checked: ids(12), left_to_answer: ids(0), left_to_check: ids(7), checks: "all" },
  appraisal: null,
  report: { version: null, state: "not_started" },
};

/** Blind title/abstract screening under way: the server hides what would give a verdict away. */
const BLIND: ReviewFlow = {
  library: ids(40),
  duplicates_removed: 0,
  title_abstract: { screened: ids(25), excluded: null, left: ids(15) },
  full_text: null,
  included: null,
  review: null,
  appraisal: null,
  report: { version: null, state: "not_started" },
};

afterEach(() => vi.unstubAllGlobals());

describe("the progress strip's steps (#1020)", () => {
  it("shows the counts behind and in hand, and names only the next step ahead", () => {
    const steps = stripSteps(AT_REVIEW, "review", SYSTEMATIC);
    expect(steps.map((s) => [s.text, s.state])).toEqual([
      ["248 screened", "done"],
      ["57 read in full", "done"],
      ["19 included", "done"],
      ["12 of 19 reviewed", "here"],
      ["appraisal", "ahead"],
    ]);
    expect(shortLine(steps, 248)).toBe("12 of 19 reviewed · 7 left");
  });

  it("never shows a hidden count as a number while blind screening is under way", () => {
    const steps = stripSteps(BLIND, "filter", SYSTEMATIC);
    expect(steps.map((s) => [s.text, s.state])).toEqual([
      ["25 of 40 screened", "here"],
      ["full text", "ahead"],
    ]);
    expect(steps.map((s) => s.text).join(" ")).not.toMatch(/\b0\b/);
    expect(shortLine(steps, 40)).toBe("25 of 40 screened · 15 left");
    // at Review with the included set still hidden, the step is named without a number
    const hidden = stripSteps({ ...AT_REVIEW, included: null, review: null }, "review", SYSTEMATIC);
    expect(hidden.find((s) => s.key === "included")?.text).toBe("included");
    expect(hidden.find((s) => s.key === "reviewed")?.text).toBe("review");
  });

  it("says a spot check is one, and does not add checked and left up to the papers", () => {
    const spot = { ...AT_REVIEW, review: { ...AT_REVIEW.review!, checked: ids(3), left_to_check: ids(2), checks: "spot" as const } };
    const steps = stripSteps(spot, "review", SYSTEMATIC);
    expect(steps.find((s) => s.key === "reviewed")?.text).toBe("spot check: 2 left");
    expect(steps.map((s) => s.text).join(" ")).not.toMatch(/of 19 reviewed/);
    expect(shortLine(steps, 248)).toBe("Spot check: 2 left"); // "left" is said once
    const done = { ...spot, review: { ...spot.review, left_to_check: ids(0) } };
    expect(stripSteps(done, "review", SYSTEMATIC).find((s) => s.key === "reviewed")?.text).toBe("spot check done");
  });

  it("leaves out full text and appraisal in a scoping review, and follows the report to sign-off", () => {
    const scoping: ReviewFlow = { ...AT_REVIEW, full_text: null, review: { ...AT_REVIEW.review!, checked: ids(19), left_to_check: ids(0) }, report: { version: 2, state: "awaiting_review" } };
    const steps = stripSteps(scoping, "synthesis", SCOPING);
    expect(steps.map((s) => s.key)).toEqual(["screened", "included", "reviewed", "report"]);
    expect(steps.at(-1)).toMatchObject({ text: "report v2 to check", state: "here" });
    const signed = stripSteps({ ...scoping, report: { version: 3, state: "signed_off" } }, "done", SCOPING);
    expect(signed.at(-1)).toMatchObject({ text: "report v3 signed off", state: "done" });
    expect(shortLine(signed, 248)).toBe("Report v3 signed off");
  });

  it("appraisal counts the studies confirmed and says what is left to confirm", () => {
    const appraising: ReviewFlow = {
      ...AT_REVIEW,
      review: { ...AT_REVIEW.review!, checked: ids(19), left_to_check: ids(0) },
      appraisal: { studies: 17, judged: ids(17, "s"), confirmed: ids(9, "s"), left_to_confirm: ids(8, "s"), not_judged: ids(0) },
    };
    const steps = stripSteps(appraising, "appraisal", SYSTEMATIC);
    expect(steps.find((s) => s.key === "appraised")).toMatchObject({ text: "9 of 17 appraised", state: "here" });
    expect(shortLine(steps, 248)).toBe("9 of 17 appraised · 8 left");
  });

  it("accepts only an answer with the counts it reads", () => {
    expect(isFlow(AT_REVIEW)).toBe(true);
    expect(isFlow({ slug: "demo", checkpoint: "review" })).toBe(false);
    expect(isFlow(null)).toBe(false);
  });
});

describe("ProgressStrip in the facts band (#1020)", () => {
  const serve = (flow: unknown) =>
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/projects/demo/flow" ? new Response(JSON.stringify(flow)) : new Response("{}", { status: 404 }),
      ),
    );

  it("keeps 'N papers' as its first item and marks the step in hand", async () => {
    serve(AT_REVIEW);
    render(<ProgressStrip slug="demo" papers={248} checkpoint="review" checkpoints={SYSTEMATIC} revision={0} />);
    const strip = screen.getByLabelText("Review progress");
    expect(within(strip).getByText("248 papers", { exact: true })).toBeInTheDocument();
    const here = await within(strip).findByText((_, el) => el?.getAttribute("aria-current") === "step");
    expect(here).toHaveTextContent("12 of 19 reviewed");
    // the phone's line is there too, shown only at the phone breakpoint (flow.css)
    expect(strip.querySelector(".flow-short")).toHaveTextContent("12 of 19 reviewed · 7 left");
  });

  it("shows only 'N papers' before screening, and when the server answers something else", async () => {
    serve(AT_REVIEW);
    const { unmount } = render(<ProgressStrip slug="demo" papers={1} checkpoint="gather.upload" checkpoints={SYSTEMATIC} revision={0} />);
    expect(screen.getByLabelText("Review progress")).toHaveTextContent(/^1 paper$/);
    unmount();
    serve({ slug: "demo" });
    render(<ProgressStrip slug="demo" papers={5} checkpoint="filter" checkpoints={SYSTEMATIC} revision={0} />);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByLabelText("Review progress")).toHaveTextContent(/^5 papers$/);
  });
});
