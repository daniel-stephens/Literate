import { describe, expect, it } from "vitest";
import type { Paper } from "../../api";
import {
  blind,
  criterionIds,
  criterionValue,
  filterFacts,
  filterRows,
  isConfirmation,
  kappaWords,
  matches,
  nextNeeding,
  readiness,
  type AgentDecision,
} from "./filterView";

const paper = (id: string, title = id): Paper => ({ id, title });
const agent = (paper_id: string, decision: AgentDecision["decision"]): AgentDecision => ({
  paper_id,
  decision,
  criterion: "I1",
  confidence: 0.8,
  reason: "why",
  checks: [],
});

const PAPERS = [paper("a"), paper("b"), paper("c"), paper("d")];

describe("filterRows", () => {
  it("puts what needs the person first, then unsure, include, exclude", () => {
    const facts = filterFacts({
      decisions: [agent("a", "exclude"), agent("b", "include"), agent("c", "unsure"), agent("d", "include")],
      human_decisions: [],
      calibration: { sample: [], labelled: [], screened: [], n: 0 },
      checks_due: ["d"],
    });
    expect(filterRows(PAPERS, facts).map((r) => r.paper.id)).toEqual(["d", "c", "b", "a"]);
  });

  it("flags calibration papers without a label, disagreements, and the person's decision as final", () => {
    const facts = filterFacts({
      decisions: [agent("a", "include"), agent("b", "include")],
      human_decisions: [{ paper_id: "a", decision: "exclude", criterion: "E1", reason: "no", by: "dana" }],
      calibration: { sample: ["a", "b"], labelled: ["a"], screened: ["a", "b"], n: 1 },
      checks_due: [],
    });
    const rows = filterRows(PAPERS, facts);
    const a = rows.find((r) => r.paper.id === "a")!;
    const b = rows.find((r) => r.paper.id === "b")!;
    expect(a).toMatchObject({ disagrees: true, needsYou: false, final: "exclude" });
    expect(b).toMatchObject({ inSample: true, needsYou: true });
    expect(blind(b)).toBe(true);
    expect(blind(a)).toBe(false);
    expect(b).toMatchObject({ final: "include", shown: null }); // the hidden verdict is not shown
    expect(matches(b, "include")).toBe(false);
    expect(matches(b, "calibration") && matches(b, "needs") && matches(b, "all")).toBe(true);
  });

  it("orders a hidden verdict as if there were none, so its place does not give it away", () => {
    const facts = filterFacts({
      decisions: [agent("a", "exclude"), agent("b", "include"), agent("c", "unsure")],
      calibration: { sample: ["a", "b"] },
      checks_due: ["c"],
    });
    // c (unsure) first; then a and b by title, although the agent's include on b would sort it
    // before a's exclude if the hidden verdicts counted
    expect(filterRows(PAPERS, facts).slice(0, 3).map((r) => r.paper.id)).toEqual(["c", "a", "b"]);
  });

  it("marks a pending blind check's papers, needing the person and hiding any verdict (H3-6b)", () => {
    const facts = filterFacts({
      decisions: [agent("a", "include")],
      check: { status: "pending", papers: ["a", "b"], latest: null },
    });
    const rows = filterRows(PAPERS, facts);
    const a = rows.find((r) => r.paper.id === "a")!;
    expect(a.inCheck && a.needsYou && blind(a)).toBe(true);
    expect(a.shown).toBeNull();
    expect(rows.find((r) => r.paper.id === "c")!.inCheck).toBe(false);
    const passed = filterRows(PAPERS, filterFacts({ check: { status: "passed", papers: ["a"], latest: null } }));
    expect(passed.some((r) => r.inCheck)).toBe(false);
  });

  it("reads a draft with missing facts as empty", () => {
    const rows = filterRows(PAPERS, filterFacts(null));
    expect(rows.every((r) => r.final === null && !r.needsYou)).toBe(true);
  });
});

describe("chips and next", () => {
  const facts = filterFacts({
    decisions: [agent("a", "unsure"), agent("b", "include")],
    calibration: { sample: ["c"] },
    checks_due: ["a"],
  });
  const rows = filterRows(PAPERS, facts);

  it("filters by what the chip names", () => {
    expect(rows.filter((r) => matches(r, "needs")).map((r) => r.paper.id).sort()).toEqual(["a", "c"]);
    expect(rows.filter((r) => matches(r, "calibration")).map((r) => r.paper.id)).toEqual(["c"]);
    expect(rows.filter((r) => matches(r, "unsure")).map((r) => r.paper.id)).toEqual(["a"]);
    expect(rows.filter((r) => matches(r, "all"))).toHaveLength(4);
  });

  it("finds the next paper that needs the person, wrapping round and skipping the one just saved", () => {
    const order = rows.map((r) => r.paper.id);
    const first = order[0];
    const second = order[1];
    expect(nextNeeding(rows, first)).toBe(second);
    expect(nextNeeding(rows, second)).toBe(first);
    expect(nextNeeding(rows.slice(0, 1), first)).toBeNull();
    expect(nextNeeding(rows, null)).toBe(first); // nothing chosen: the first that needs you
    expect(nextNeeding(rows, "gone")).toBe(first); // the saved paper left the filtered list
  });
});

describe("readiness", () => {
  it("lists unlabelled calibration papers, undecided papers and checks due", () => {
    const facts = filterFacts({
      decisions: [agent("a", "include")],
      calibration: { sample: ["a", "b"] },
      checks_due: ["a"],
    });
    const ready = readiness(filterRows(PAPERS, facts), facts);
    expect(ready).toEqual({
      unlabelled: ["a", "b"],
      calibration: ["a", "b"],
      undecided: ["b", "c", "d"],
      due: ["a"],
      allByPerson: false,
    });
  });

  it("a labelled calibration paper the agent never screened still blocks, as on the server", () => {
    const facts = filterFacts({
      decisions: [agent("a", "include")],
      human_decisions: ["a", "b"].map((id) => ({ paper_id: id, decision: "include", criterion: "I1", reason: "r", by: "dana" })),
      calibration: { sample: ["a", "b"], labelled: ["a", "b"], screened: ["a"] },
    });
    expect(readiness(filterRows(PAPERS, facts), facts)).toMatchObject({ unlabelled: [], calibration: ["b"] });
  });

  it("before the agent runs, unlabelled papers gate the run but not approval", () => {
    const facts = filterFacts({ calibration: { sample: ["a"] } });
    expect(readiness(filterRows(PAPERS, facts), facts)).toMatchObject({ unlabelled: ["a"], calibration: [] });
  });

  it("a screening by people alone needs no calibration", () => {
    const human = PAPERS.map((p) => ({ paper_id: p.id, decision: "include" as const, criterion: "manual", reason: "r", by: "dana" }));
    const facts = filterFacts({ human_decisions: human, calibration: { sample: ["a"] } });
    expect(readiness(filterRows(PAPERS, facts), facts)).toMatchObject({ calibration: [], allByPerson: true });
  });
});

describe("words and values", () => {
  it("reads kappa in Landis and Koch's words", () => {
    expect([null, -0.1, 0.1, 0.3, 0.5, 0.7, 0.9].map(kappaWords)).toEqual([
      "not defined: one side gave the same answer every time",
      "poor",
      "slight",
      "fair",
      "moderate",
      "substantial",
      "almost perfect",
    ]);
  });

  it("joins criterion ids, and reads them back", () => {
    expect(criterionValue([])).toBe("manual");
    expect(criterionValue(["I1", "E2"])).toBe("I1,E2");
    expect(criterionIds("I1, E2")).toEqual(["I1", "E2"]);
    expect(criterionIds("manual")).toEqual([]);
  });

  it("tells a confirmation by the prefix core/decisions.py gives it", () => {
    const decision = { paper_id: "a", decision: "include" as const, criterion: "I1", by: "dana" };
    expect(isConfirmation({ ...decision, reason: "confirmed: fits" })).toBe(true);
    expect(isConfirmation({ ...decision, reason: "my own reason" })).toBe(false);
  });
});
