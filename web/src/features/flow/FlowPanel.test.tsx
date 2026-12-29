import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowIds, ReviewFlow } from "../../api";
import FlowPanel, { flowSections } from "./FlowPanel";
import ProgressStrip from "./ProgressStrip";

const ids = (list: string[]): FlowIds => ({ count: list.length, ids: list });
const SYSTEMATIC = ["project", "scoping", "gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis", "done"];

/** At Appraisal: four papers, three sought, two included, one study left to confirm. */
const FLOW: ReviewFlow = {
  library: ids(["p1", "p2", "p3", "p4"]),
  duplicates_removed: 1,
  title_abstract: { screened: ids(["p1", "p2", "p3", "p4"]), excluded: ids(["p4"]), left: ids([]) },
  full_text: {
    sought: ids(["p1", "p2", "p3"]),
    not_retrieved: ids([]),
    read: ids(["p1", "p2", "p3"]),
    excluded: [{ reason: "E2", text: "No accuracy reported", count: 1, ids: ["p3"] }],
    left: ids([]),
  },
  included: ids(["p1", "p2"]),
  review: { papers: 2, answered: ids(["p1", "p2"]), checked: ids(["p1", "p2"]), left_to_answer: ids([]), left_to_check: ids([]), checks: "all" },
  appraisal: { studies: 2, judged: ids(["s1", "s2"]), confirmed: ids(["s1"]), left_to_confirm: ids(["s2"]), not_judged: ids([]) },
  report: { version: null, state: "not_started" },
};

const PAPERS = [
  { id: "p1", title: "Alpha: detective stories", year: 2024 },
  { id: "p2", title: "Beta: long contracts", year: 2025 },
  { id: "p3", title: "Gamma: no numbers", year: 2023 },
  { id: "p4", title: "Delta: off topic", year: 2022 },
];

afterEach(() => vi.unstubAllGlobals());

describe("the Paper flow panel's counts (#1021)", () => {
  it("lists every count with its ids, the full-text exclusions by reason, and the gates' lists", () => {
    const sections = flowSections(FLOW);
    expect(sections.map((s) => s.title)).toEqual(["Title and abstract", "Full text", "Included", "Review", "Appraisal"]);
    const all = sections.flatMap((s) => s.rows);
    expect(all.find((r) => r.key === "library")).toMatchObject({ count: 4, note: "1 duplicate removed before screening" });
    expect(all.find((r) => r.key === "ft-E2")).toMatchObject({ label: "excluded: No accuracy reported", count: 1, ids: ["p3"] });
    // straight from the gate: what Approve waits for
    expect(all.find((r) => r.key === "left-to-confirm")).toMatchObject({ count: 1, ids: ["s2"], studies: true, note: "The approval's own list." });
    expect(all.find((r) => r.key === "left-to-check")).toMatchObject({ count: 0, note: "The approval's own list." });
  });

  it("says a hidden count is hidden, never 0, and leaves out the steps not reached", () => {
    const blind: ReviewFlow = {
      ...FLOW,
      title_abstract: { screened: ids(["p1", "p2"]), excluded: null, left: ids(["p3", "p4"]) },
      full_text: null,
      included: null,
      review: null,
      appraisal: null,
    };
    const sections = flowSections(blind);
    expect(sections.map((s) => s.title)).toEqual(["Title and abstract"]);
    const excluded = sections[0].rows.find((r) => r.key === "ta-excluded");
    expect(excluded).toMatchObject({ count: "hidden", ids: [] });
    expect(excluded?.note).toMatch(/^Hidden until you've decided/);
    const fullTextHidden = flowSections({ ...FLOW, full_text: { ...FLOW.full_text!, excluded: null } });
    expect(fullTextHidden[1].rows.find((r) => r.key === "ft-excluded")).toMatchObject({ count: "hidden" });
  });

  it("says a spot check is one, so checked and left to check need not add up", () => {
    const spot = flowSections({ ...FLOW, review: { ...FLOW.review!, checked: ids(["p1"]), left_to_check: ids([]), checks: "spot" } });
    expect(spot.find((s) => s.title === "Review")?.rows.find((r) => r.key === "left-to-check")?.note).toMatch(/^A spot check/);
  });
});

describe("opening the Paper flow panel from the strip (#1021)", () => {
  const serve = () =>
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const json = (data: unknown) => new Response(JSON.stringify(data));
        if (url === "/api/projects/demo/flow") return json(FLOW);
        if (url === "/api/projects/demo/papers") return json({ papers: PAPERS });
        if (url === "/api/projects/demo/appraisal") {
          return json({ tool: {}, studies: [{ study_id: "s2", primary_report: "p2", report_ids: ["p2"], judgements: [], confirmed: 0 }] });
        }
        return new Response("{}", { status: 404 });
      }),
    );

  it("shows a count's papers by title, a study by its report's title, and a hidden count as hidden", async () => {
    serve();
    render(<ProgressStrip slug="demo" papers={4} checkpoint="appraisal" checkpoints={SYSTEMATIC} revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "Paper flow" }));
    const panel = screen.getByRole("dialog", { name: "Paper flow" });
    await userEvent.click(within(panel).getByRole("button", { name: "See the 1 paper: excluded: No accuracy reported" }));
    const chosen = within(panel).getByRole("region", { name: "The paper: excluded: No accuracy reported" });
    expect(await within(chosen).findByText("Gamma: no numbers")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "See the 1 study: left to confirm before approval" }));
    const studies = within(panel).getByRole("region", { name: "The study: left to confirm before approval" });
    expect(await within(studies).findByText("Beta: long contracts")).toBeInTheDocument();
    // a count of nothing opens nothing
    expect(within(panel).queryByRole("button", { name: /left to check before approval/ })).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    // and Close, for a phone, which has no Escape key
    await userEvent.click(screen.getByRole("button", { name: "Paper flow" }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Paper flow" })).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("the chosen list in the Paper flow panel (#1028)", () => {
  /** /papers and /appraisal answer as given; "wait" never answers, a number is that status. */
  const serve = (papers: unknown, appraisal: unknown) =>
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        const answer = (what: unknown) =>
          what === "wait"
            ? new Promise<Response>(() => {})
            : Promise.resolve(typeof what === "number" ? new Response(JSON.stringify({ detail: "down" }), { status: what }) : new Response(JSON.stringify(what)));
        if (url === "/api/projects/demo/papers") return answer(papers);
        if (url === "/api/projects/demo/appraisal") return answer(appraisal);
        return Promise.resolve(new Response("{}", { status: 404 }));
      }),
    );
  const APPRAISAL = { tool: {}, studies: [{ study_id: "s2", primary_report: "p2", report_ids: ["p2"], judgements: [], confirmed: 0 }] };
  const panel = () => screen.getByRole("dialog", { name: "Paper flow" });

  it("follows the latest counts: the list takes the new ids, and goes when its count is gone (R1-1)", async () => {
    serve({ papers: PAPERS }, APPRAISAL);
    const one = { ...FLOW, included: ids(["p1"]) };
    const { rerender } = render(<FlowPanel slug="demo" flow={one} onClose={() => {}} />);
    await userEvent.click(within(panel()).getByRole("button", { name: "See the 1 paper: included: the final set" }));
    expect(await within(panel()).findByText("Alpha: detective stories")).toBeInTheDocument();
    // a reload while the list is open: one more paper included
    rerender(<FlowPanel slug="demo" flow={{ ...one, included: ids(["p1", "p2", "p3"]) }} onClose={() => {}} />);
    const list = within(panel()).getByRole("region", { name: "The papers: included: the final set" });
    expect(within(list).getByRole("heading")).toHaveTextContent("Included: the final set: 3 papers");
    expect(within(list).getByText("Gamma: no numbers")).toBeInTheDocument();
    // and none: no list is left behind without a way to close it
    rerender(<FlowPanel slug="demo" flow={{ ...one, included: ids([]) }} onClose={() => {}} />);
    expect(within(panel()).queryByRole("region", { name: /included: the final set/ })).not.toBeInTheDocument();
  });

  it("says the titles are being read, and never shows ids in their place (R1-3)", async () => {
    serve("wait", APPRAISAL);
    render(<FlowPanel slug="demo" flow={FLOW} onClose={() => {}} />);
    await userEvent.click(within(panel()).getByRole("button", { name: "See the 1 paper: excluded: No accuracy reported" }));
    expect(within(panel()).getByText("Reading the titles…")).toBeInTheDocument();
    expect(within(panel()).queryByText("p3")).not.toBeInTheDocument();
  });

  it("says when the papers could not be read (R1-2)", async () => {
    serve(500, APPRAISAL);
    render(<FlowPanel slug="demo" flow={FLOW} onClose={() => {}} />);
    await userEvent.click(within(panel()).getByRole("button", { name: "See the 1 paper: excluded: No accuracy reported" }));
    expect(await within(panel()).findByText(/^The titles could not be read/)).toBeInTheDocument();
    expect(within(panel()).queryByText("p3")).not.toBeInTheDocument();
  });

  it("says when the studies could not be read, and does not ask for them before a study count is chosen (R1-2, R1-6)", async () => {
    serve({ papers: PAPERS }, 500);
    render(<FlowPanel slug="demo" flow={FLOW} onClose={() => {}} />);
    const asked = () => vi.mocked(fetch).mock.calls.filter(([url]) => url === "/api/projects/demo/appraisal").length;
    expect(asked()).toBe(0);
    await userEvent.click(within(panel()).getByRole("button", { name: "See the 1 study: left to confirm before approval" }));
    expect(await within(panel()).findByText(/^The titles could not be read/)).toBeInTheDocument();
    expect(asked()).toBe(1);
    expect(within(panel()).queryByText("s2")).not.toBeInTheDocument();
  });
});
