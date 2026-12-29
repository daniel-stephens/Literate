import { describe, expect, it } from "vitest";
import {
  findQuote,
  locateQuote,
  needsFirst,
  nextCell,
  paperState,
  pieces,
  quoteFragments,
  reviewFacts,
  reviewReadiness,
  reviewRows,
  rowMatches,
  type AnswerFact,
  type Cell,
  type PaperState,
  type ReviewRow,
} from "./reviewView";

const QUESTIONS = [
  { id: "Q1", text: "Which benchmark?", answer_type: "text", categories: [] },
  { id: "Q2", text: "Code released?", answer_type: "yes_no", categories: [] },
];

function answer(paper_id: string, question_id: string, changes: Partial<AnswerFact> = {}): AnswerFact {
  return {
    paper_id,
    question_id,
    answer: "LongBench",
    found: true,
    quote: "We introduce LongBench",
    page: 1,
    quote_check: "exact",
    by: "review-agent",
    verified_by: null,
    source: "agent",
    ...changes,
  };
}

const PAPERS = [
  { id: "a", title: "Alpha" },
  { id: "b", title: "Beta" },
  { id: "c", title: "Gamma" },
];

describe("reviewRows", () => {
  const facts = reviewFacts({
    questions: QUESTIONS,
    included: ["a", "b", "c"],
    answers: [
      answer("a", "Q1"),
      answer("a", "Q2", { quote_check: "fuzzy" }),
      answer("b", "Q1", { quote_check: "not_found" }),
      answer("b", "Q2", { source: "person", by: "dana", verified_by: "dana" }),
      answer("c", "Q1", { quote_check: "wrong_page", source: "person", by: "dana" }),
    ],
    calibration: { sample: ["a"], unchecked: ["a"], unanswered: [], compared: 0, agreement: null },
    checks_due: ["b Q1"],
    notes: ["c"],
  });
  const rows = reviewRows(PAPERS, facts);

  it("gives a row per included paper and a cell per question, empty when unanswered", () => {
    const c = rows.find((r) => r.paper.id === "c")!;
    expect(c.cells.map((cell) => cell.answer?.question_id ?? null)).toEqual(["Q1", null]);
    expect(c.hasNote).toBe(true);
  });

  it("marks failed checks due and unchecked calibration answers as needing the person", () => {
    const flags = Object.fromEntries(rows.map((r) => [r.paper.id, r.cells.map((cell) => cell.needsYou)]));
    expect(flags).toEqual({ a: [true, true], b: [true, false], c: [false, false] });
    const blind = Object.fromEntries(rows.map((r) => [r.paper.id, r.cells.map((cell) => cell.blind)]));
    expect(blind).toEqual({ a: [true, true], b: [false, false], c: [false, false] }); // only a's calibration answers
    expect(rows.find((r) => r.paper.id === "c")!.failed).toBe(true); // a person's failed check still shows
  });

  it("puts what needs the person first, then failed quote checks", () => {
    expect(rows.map((r) => r.paper.id)).toEqual(["b", "a", "c"]); // both need you; b's quote failed
    const later = reviewRows(PAPERS, { ...facts, checks_due: [], calibration: null });
    expect(later.map((r) => r.paper.id)).toEqual(["b", "c", "a"]);
  });

  it("filters by chip", () => {
    expect(rows.filter((r) => rowMatches(r, "failed")).map((r) => r.paper.id)).toEqual(["b", "c"]);
    expect(rows.filter((r) => rowMatches(r, "calibration")).map((r) => r.paper.id)).toEqual(["a"]);
  });

  it("finds the next cell that needs the person, wrapping round", () => {
    expect(nextCell(rows, { paper: "a", question: "Q1" })).toEqual({ paper: "a", question: "Q2" });
    expect(nextCell(rows, { paper: "a", question: "Q2" })).toEqual({ paper: "b", question: "Q1" }); // wraps
    expect(nextCell(rows, { paper: "b", question: "Q1" })).toEqual({ paper: "a", question: "Q1" });
    expect(nextCell([], null)).toBeNull();
    expect(nextCell(rows, null)).toEqual({ paper: "b", question: "Q1" }); // nothing chosen: the first
    expect(nextCell(rows, { paper: "gone", question: "Q1" })).toEqual({ paper: "b", question: "Q1" });
  });

  it("says what blocks approval", () => {
    expect(reviewReadiness(rows, facts)).toEqual({
      unanswered: ["c"],
      calibration: ["a"],
      calibrationToCheck: ["a"],
      due: ["b Q1"],
      allByPerson: false,
      clear: false,
    });
  });

  it.each([
    ["nothing", {}, true],
    ["an answer to check", { checks_due: ["a Q1"] }, false],
    ["a paper without an answer", { included: ["a", "b"] }, false],
    ["a calibration paper to check", { calibration: { sample: ["a"], unchecked: ["a"], unanswered: [], compared: 0, agreement: null } }, false],
    ["a calibration paper the agent has not answered", { calibration: { sample: ["a"], unchecked: [], unanswered: ["a"], compared: 0, agreement: null } }, false],
  ])("is clear only with nothing left: %s", (_, left, clear) => {
    const one = reviewFacts({ questions: QUESTIONS.slice(0, 1), included: ["a"], answers: [answer("a", "Q1")], ...left });
    expect(reviewReadiness(reviewRows(PAPERS, one), one).clear).toBe(clear);
  });

  it("asks again for a person's answer from another line of versions, hidden like a blind one", () => {
    const merged = reviewFacts({
      questions: QUESTIONS,
      included: ["a"],
      answers: [answer("a", "Q1"), answer("a", "Q2", { source: "person", by: "dana" })],
      calibration: { sample: ["a"], unchecked: ["a"], unanswered: [], compared: 0, agreement: null, again: ["a Q2"] },
    });
    const [row] = reviewRows(PAPERS, merged);
    const q2 = row.cells[1];
    expect([q2.needsYou, q2.blind, q2.again]).toEqual([true, true, true]); // looked finished before #268
    expect(row.cells[0].again).toBe(false);
    expect(nextCell(reviewRows(PAPERS, merged), { paper: "a", question: "Q1" })).toEqual({ paper: "a", question: "Q2" });
  });

  it("needs no calibration when every answer is a person's", () => {
    const manual = reviewFacts({
      questions: QUESTIONS.slice(0, 1),
      included: ["a"],
      answers: [answer("a", "Q1", { source: "person", by: "dana" })],
      calibration: { sample: ["a"], unchecked: [], unanswered: ["a"], compared: 0, agreement: null },
    });
    expect(reviewReadiness(reviewRows(PAPERS, manual), manual)).toMatchObject({ calibration: [], allByPerson: true });
  });

  it("reads a draft with missing facts as empty", () => {
    expect(reviewRows(PAPERS, reviewFacts(null))).toEqual([]);
  });
});

describe("findQuote", () => {
  const page = "Intro.  We  intro-\nduce LongBench, a benchmark\nfor long-context ﬁles. Results “matter”.";

  it("finds a quote word for word, and maps it to the original text", () => {
    const [[start, end]] = findQuote(page, "LongBench, a benchmark");
    expect(page.slice(start, end)).toBe("LongBench, a benchmark");
  });

  it("ignores spacing, case, ligatures and curly quotes", () => {
    const [[start, end]] = findQuote(page, 'a BENCHMARK for long-context files. Results "matter"');
    expect(page.slice(start, end)).toBe("a benchmark\nfor long-context ﬁles. Results “matter”");
  });

  it("drops hyphens as the server's quote check does", () => {
    // a word broken across a line, and a hyphen inside a word, are dropped (core/quotes.py)
    const [[start, end]] = findQuote(page, "We introduce LongBench");
    expect(page.slice(start, end)).toBe("We  intro-\nduce LongBench");
    expect(findQuote(page, "intro-duce LongBench")).toHaveLength(1);
    expect(findQuote("an 8B-\nInstruct model", "8B-Instruct")).toHaveLength(1);
    expect(findQuote("a multi-step task", "a multistep task")).toHaveLength(1);
    expect(findQuote("pages 3-5", "pages 35")).toEqual([]); // before a digit a hyphen stays
    expect(findQuote("soft\u00adhyphen", "softhyphen")).toHaveLength(1);
  });

  it("drops framing ellipses and finds an elided quote fragment by fragment", () => {
    expect(quoteFragments("... LongBench, a benchmark … Results …")).toEqual(["LongBench, a benchmark", "Results"]);
    const ranges = findQuote(page, "...Intro. … Results “matter”");
    expect(ranges.map(([s, e]) => page.slice(s, e))).toEqual(["Intro.", "Results “matter”"]);
  });

  it("returns nothing for a quote that is not there", () => {
    expect(findQuote(page, "a made-up claim of 99% accuracy")).toEqual([]);
  });

  it("looks on the cited page first, then the pages next to it", () => {
    const pages = [
      { page: 1, text: "first page" },
      { page: 2, text: "second page with the claim" },
    ];
    expect(locateQuote(pages, "with the claim", 1)).toEqual({ page: 2, ranges: [[12, 26]] });
    expect(locateQuote(pages, "nowhere at all", 1)).toBeNull();
  });

  it("cuts text into plain and marked pieces", () => {
    expect(pieces("abcdef", [[1, 3], [2, 4]])).toEqual([
      { text: "a", mark: false },
      { text: "bc", mark: true },
      { text: "d", mark: true },
      { text: "ef", mark: false },
    ]);
  });
});

describe("paperState and needsFirst (#1013)", () => {
  const answer = (more: Partial<AnswerFact> = {}): AnswerFact => ({
    paper_id: "p", question_id: "Q1", answer: "x", found: true, quote: "q", page: 1, quote_check: "exact", by: "review-agent", verified_by: null, source: "agent", ...more,
  });
  const cell = (more: Partial<Cell> = {}): Cell => ({
    question: { id: "Q1", text: "?", answer_type: "text", categories: [] }, answer: answer(), needsYou: false, failed: false, blind: false, again: false, ...more,
  });
  const paper = (title: string, ...cells: Cell[]): ReviewRow => ({
    paper: { id: title, title }, cells, inSample: false, needsYou: cells.some((c) => c.needsYou), failed: cells.some((c) => c.failed), hasNote: false, chatWithheld: false,
  });
  const by = (name: string) => cell({ answer: answer({ source: "person", verified_by: name }) });
  const failed = { failed: true, needsYou: true, answer: answer({ quote_check: "not_found" }) };

  it.each<[string, ReviewRow, PaperState]>([
    ["what is due", paper("a", cell({ needsYou: true }), cell()), { mark: "needs", words: "1 to check" }],
    ["a failed quote check", paper("a", cell(failed), cell({ needsYou: true })), { mark: "problem", words: "Quote: not found · 2 to check" }],
    ["a failed check a person has dealt with", paper("a", cell({ failed: true, answer: answer({ quote_check: "not_found", source: "person", verified_by: "dana" }) })), { mark: "done", words: "Checked by dana" }],
    ["a hidden answer, without its failed check", paper("a", cell({ ...failed, blind: true })), { mark: "needs", words: "Calibration · answer first" }],
    ["an earlier answer to give again", paper("a", cell({ needsYou: true, blind: true, again: true })), { mark: "needs", words: "Calibration · answer again" }],
    ["no answer", paper("a", cell({ answer: null })), { mark: "none", words: "Not answered yet" }],
    ["some answers", paper("a", cell({ answer: null }), cell()), { mark: "none", words: "1 of 2 answered" }],
    ["the agent's answers, none due", paper("a", cell(), cell()), { mark: "none", words: "Answered by the agent" }],
    ["some checked", paper("a", by("dana"), cell()), { mark: "none", words: "1 of 2 checked" }],
    ["two people", paper("a", by("dana"), by("lee")), { mark: "done", words: "Checked by dana and lee" }],
    ["more people", paper("a", by("dana"), by("lee"), by("kim")), { mark: "done", words: "Checked by dana and 2 others" }],
  ])("says %s", (_, row, state) => expect(paperState(row)).toEqual(state));

  it("does not tell a hidden failed check by the paper's place", () => {
    const rows = [paper("b", cell({ ...failed, blind: true })), paper("a", cell({ needsYou: true, blind: true })), paper("0", cell())];
    expect(needsFirst(rows).map((r) => r.paper.title)).toEqual(["a", "b", "0"]);
  });
});
