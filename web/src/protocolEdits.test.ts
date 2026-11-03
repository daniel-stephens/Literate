import { describe, expect, it } from "vitest";
import {
  addItem,
  allIds,
  emptyProtocol,
  fromDraft,
  moveItem,
  nextId,
  parseCategories,
  problems,
  removeItem,
  setQuestion,
  setText,
  toText,
  type ProtocolData,
} from "./protocolEdits";

const q = (id: string, extra: object = {}) => ({
  id,
  text: `${id} text`,
  answer_type: "text" as const,
  categories: [],
  kind: "extract" as const,
  serves: [],
  ...extra,
});

const BASE: ProtocolData = {
  review_question: "Why?",
  research_questions: [
    { id: "RQ1", text: "First" },
    { id: "RQ2", text: "Second" },
  ],
  questions: [q("Q1", { serves: ["RQ1", "RQ2"] }), q("Q2", { duplicate_of: "Q1" }), q("Q4")],
  inclusion: [{ id: "I1", text: "Fits" }],
  exclusion: [],
  recommendation: { review_type: "scoping", reason: "Broad" },
};

describe("protocolEdits", () => {
  it("keeps fields the form does not edit", () => {
    const loaded = fromDraft({ ...BASE, suggestions: [{ id: "S1", kind: "question", text: "More?" }] });
    expect(loaded?.recommendation).toEqual({ review_type: "scoping", reason: "Broad" });
    expect(loaded?.suggestions).toHaveLength(1);
    expect(JSON.parse(toText(loaded as ProtocolData))).toEqual({
      ...BASE,
      suggestions: [{ id: "S1", kind: "question", text: "More?" }],
    });
    expect(fromDraft(undefined)).toBeNull();
    expect(fromDraft({ questions: [] })).toBeNull(); // no review question: not a protocol
  });

  it("gives a new item the next free id and never renumbers", () => {
    expect(nextId("questions", BASE.questions)).toBe("Q5"); // after Q4, not the gap at Q3
    expect(nextId("exclusion", [])).toBe("E1");
    const added = addItem(BASE, "research_questions");
    expect(added.research_questions.map((r) => r.id)).toEqual(["RQ1", "RQ2", "RQ3"]);
    const removed = removeItem(BASE, "questions", "Q1");
    expect(removed.questions.map((x) => x.id)).toEqual(["Q2", "Q4"]);
    expect(addItem(removed, "questions").questions.at(-1)).toMatchObject({ id: "Q5", source: "user", text: "" });
    // a removed last item's id is not reused when the edited version's ids are passed as taken
    const noQ4 = removeItem(BASE, "questions", "Q4");
    expect(addItem(noQ4, "questions").questions.at(-1)?.id).toBe("Q3"); // without: the list alone
    expect(addItem(noQ4, "questions", allIds(BASE)).questions.at(-1)?.id).toBe("Q5");
    expect(allIds(BASE)).toEqual(["RQ1", "RQ2", "Q1", "Q2", "Q4", "I1"]);
  });

  it("drops a removed research question from serves and a removed question from duplicate_of", () => {
    const noRq = removeItem(BASE, "research_questions", "RQ1");
    expect(noRq.questions[0].serves).toEqual(["RQ2"]);
    const noQ1 = removeItem(BASE, "questions", "Q1");
    expect(noQ1.questions[0].duplicate_of).toBeNull();
  });

  it("moves an item without changing ids, and not past either end", () => {
    const moved = moveItem(BASE, "questions", "Q4", -1);
    expect(moved.questions.map((x) => x.id)).toEqual(["Q1", "Q4", "Q2"]);
    expect(moveItem(BASE, "questions", "Q1", -1)).toBe(BASE);
    expect(moveItem(BASE, "questions", "Q4", 1)).toBe(BASE);
  });

  it("keeps a question's fields consistent", () => {
    const category = setQuestion(BASE, "Q1", { answer_type: "category", categories: ["a", "b"] });
    expect(category.questions[0]).toMatchObject({ answer_type: "category", categories: ["a", "b"] });
    const gap = setQuestion(category, "Q1", { kind: "gap" });
    expect(gap.questions[0]).toMatchObject({ kind: "gap", answer_type: "text", categories: [] });
    expect(parseCategories(" a \n\n b\n")).toEqual(["a", "b"]);
  });

  it("says what stops a save", () => {
    expect(problems(BASE)).toEqual([]);
    expect(problems(emptyProtocol())).toEqual(["Write the review question.", "Q1 is empty."]);
    const allGap = { ...BASE, questions: BASE.questions.map((x) => ({ ...x, kind: "gap" as const })) };
    expect(problems(allGap)).toContain("At least one question must be answered from each paper.");
    const blank = setText(BASE, "inclusion", "I1", "  ");
    expect(problems(blank)).toEqual(["I1 is empty."]);
    const one = setQuestion(BASE, "Q1", { answer_type: "category", categories: ["a"] });
    expect(problems(one)).toEqual(["Q1 needs at least two different categories."]);
    const twice = setQuestion(BASE, "Q1", { answer_type: "category", categories: ["a", "b", "a"] });
    expect(problems(twice)).toEqual(["Q1 lists a category twice."]);
    expect(problems({ ...BASE, questions: [] })).toEqual(["Add at least one question."]);
    const twiceId = { ...BASE, inclusion: [...BASE.inclusion, { id: "I1", text: "Again" }] };
    expect(problems(twiceId)).toEqual(["I1 is used twice."]);
  });
});
