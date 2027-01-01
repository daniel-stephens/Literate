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
  // as the server sends it from Review on: the step is not reached, its counts all 0
  appraisal: { studies: 17, judged: ids(0), confirmed: ids(0), left_to_confirm: ids(0), not_judged: ids(17, "s") },
  report: { version: null, state: "not_started" },
};

/** Blind title/abstract screening under way: the server hides what would give a verdict away. */
const BLIND: ReviewFlow = {
  library: ids(40),
  duplicates_removed: 0,
  title_abstract: { screened: ids(25), excluded: null, left: ids(15) },
  // the server sends full text during Filter in a review that has it: nothing sought yet
  full_text: { sought: ids(0), not_retrieved: ids(0), read: ids(0), excluded: [], left: ids(0) },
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
      ["appraisal", "ahead"], // its 0 counts are not shown (#1023 R1-3)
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

  it("says a spot check is one, and done only once every paper is answered and the sample checked (#1023 R1-1)", () => {
    const review = (answered: number, toCheck: number) => ({
      ...AT_REVIEW,
      review: { ...AT_REVIEW.review!, answered: ids(answered), checked: ids(0), left_to_answer: ids(19 - answered, "a"), left_to_check: ids(toCheck, "c"), checks: "spot" as const },
    });
    const at = (flow: ReviewFlow) => stripSteps(flow, "review", SYSTEMATIC);
    // just entered Review: nothing answered, and the gate has nothing to check yet
    expect(at(review(0, 0)).find((s) => s.key === "reviewed")?.text).toBe("0 of 19 answered");
    expect(shortLine(at(review(0, 0)), 248)).toBe("0 of 19 answered · 19 left");
    expect(at(review(7, 2)).find((s) => s.key === "reviewed")?.text).toBe("7 of 19 answered");
    expect(at(review(19, 2)).find((s) => s.key === "reviewed")?.text).toBe("spot check: 2 to check");
    expect(at(review(19, 0)).find((s) => s.key === "reviewed")?.text).toBe("spot check done");
    expect(at(review(19, 2)).map((s) => s.text).join(" ")).not.toMatch(/of 19 reviewed/);
    // people answered 4 sample papers before the agent ran: answered and left agree (#1023 R2-1)
    const byPeople = { ...review(0, 0), review: { ...review(0, 0).review!, left_to_answer: ids(15, "a") } };
    expect(shortLine(at(byPeople), 248)).toBe("4 of 19 answered · 15 left");
    // every paper has a final answer but the agent missed one: not done
    const missed = { ...review(18, 0), review: { ...review(18, 0).review!, left_to_answer: ids(0) } };
    expect(at(missed).find((s) => s.key === "reviewed")?.text).toBe("19 of 19 answered");
  });

  it("counts what is left as the papers not answered and those to check, once each (#1023 R1-2)", () => {
    // all checks: 3 of 19 answered, none checked; the gate lists the 3 answered to check
    const partWay: ReviewFlow = {
      ...AT_REVIEW,
      review: { papers: 19, answered: ids(3), checked: ids(0), left_to_answer: ids(16, "a"), left_to_check: ids(3), checks: "all" },
    };
    expect(shortLine(stripSteps(partWay, "review", SYSTEMATIC), 248)).toBe("0 of 19 reviewed · 19 left");
    // a paper on both lists counts once
    const both = { ...partWay, review: { ...partWay.review!, left_to_answer: ids(16, "p"), left_to_check: ids(3, "p") } };
    expect(shortLine(stripSteps(both, "review", SYSTEMATIC), 248)).toBe("0 of 19 reviewed · 16 left");
    // appraisal: 3 judged, 2 confirmed, 14 not judged yet
    const appraising: ReviewFlow = {
      ...AT_REVIEW,
      appraisal: { studies: 17, judged: ids(3, "s"), confirmed: ids(2, "s"), left_to_confirm: ids(1, "t"), not_judged: ids(14, "n") },
    };
    expect(shortLine(stripSteps(appraising, "appraisal", SYSTEMATIC), 248)).toBe("2 of 17 appraised · 15 left");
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
    const strip = screen.getByRole("group", { name: "Papers at each step" });
    expect(within(strip).getByText("248 papers", { exact: true })).toBeInTheDocument();
    const here = await within(strip).findByText((_, el) => el?.getAttribute("aria-current") === "step");
    expect(here).toHaveTextContent("12 of 19 reviewed");
    // the phone's line is there too, shown only at the phone breakpoint (flow.css)
    expect(strip.querySelector(".flow-short")).toHaveTextContent("12 of 19 reviewed · 7 left");
  });

  it("shows only 'N papers' before screening, and when the server answers something else", async () => {
    serve(AT_REVIEW);
    const { unmount } = render(<ProgressStrip slug="demo" papers={1} checkpoint="gather.upload" checkpoints={SYSTEMATIC} revision={0} />);
    expect(screen.getByRole("group", { name: "Papers at each step" })).toHaveTextContent(/^1 paper$/);
    unmount();
    serve({ slug: "demo" });
    render(<ProgressStrip slug="demo" papers={5} checkpoint="filter" checkpoints={SYSTEMATIC} revision={0} />);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByRole("group", { name: "Papers at each step" })).toHaveTextContent(/^5 papers$/);
  });
});
