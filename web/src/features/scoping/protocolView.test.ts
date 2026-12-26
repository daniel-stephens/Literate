import { describe, expect, it } from "vitest";
import { answerLabel, readProtocol } from "./protocolView";

const WRAPPED = `review_question: How are large language models evaluated when the task requires reading a whole book rather
  than a paragraph?
questions:
- id: Q1
  text: Which benchmark is used?
  answer_type: text
  categories: []
  source: agent
  duplicate_of: null
- id: Q2
  text: What kind of score?
  answer_type: category
  categories:
  - accuracy
  - human
  source: user
  duplicate_of: Q1
inclusion:
- id: I1
  text: Evaluates an LLM
exclusion:
- id: E1
  text: Not in English
recommendation:
  review_type: scoping
  reason: A mapping question.
clarifying_questions:
- Should multimodal documents count when the paper only evaluates figures and not the prose of a long
  document?
`;

describe("readProtocol", () => {
  it("reads a wrapped protocol, including lists and a recommendation", () => {
    const protocol = readProtocol(WRAPPED);
    expect(protocol?.reviewQuestion).toBe(
      "How are large language models evaluated when the task requires reading a whole book rather than a paragraph?",
    );
    expect(protocol?.questions).toEqual([
      {
        id: "Q1",
        text: "Which benchmark is used?",
        answerType: "text",
        categories: [],
        kind: "extract",
        serves: [],
        source: "agent",
        duplicateOf: null,
      },
      {
        id: "Q2",
        text: "What kind of score?",
        answerType: "category",
        categories: ["accuracy", "human"],
        kind: "extract",
        serves: [],
        source: "user",
        duplicateOf: "Q1",
      },
    ]);
    expect(protocol?.researchQuestions).toEqual([]); // a protocol from before research questions
    expect(protocol?.inclusion).toEqual([{ id: "I1", text: "Evaluates an LLM" }]);
    expect(protocol?.exclusion).toEqual([{ id: "E1", text: "Not in English" }]);
    expect(protocol?.recommendation).toEqual({ reviewType: "scoping", reason: "A mapping question." });
    expect(protocol?.clarifying[0]).toMatch(/figures and not the prose of a long document\?$/);
  });

  it("reads the short draft the stage view is tested with", () => {
    const protocol = readProtocol("review_question: Why\nquestions:\n- id: Q1\n  text: How\n");
    expect(protocol?.reviewQuestion).toBe("Why");
    expect(protocol?.questions[0]).toMatchObject({ id: "Q1", text: "How", answerType: "text" });
  });

  it("reads a quoted question and a flow-style list item", () => {
    const protocol = readProtocol(
      "review_question: 'Why: a colon'\nquestions:\n- {id: Q1, text: How}\n",
    );
    expect(protocol?.reviewQuestion).toBe("Why: a colon");
    expect(protocol?.questions[0]?.text).toBe("How");
  });

  it("returns null when there is no review question", () => {
    expect(readProtocol("questions: []\n")).toBeNull();
    expect(readProtocol("not yaml: [\n")).toBeNull();
  });
});

describe("answerLabel", () => {
  it("names the known answer types", () => {
    expect(answerLabel("yes_no")).toBe("Yes / no");
    expect(answerLabel("custom")).toBe("custom");
  });
});

describe("suggestions", () => {
  it("reads the suggested additions apart from the protocol", () => {
    const view = readProtocol(
      [
        "review_question: Why?",
        "questions:",
        "- id: Q1",
        "  text: How?",
        "suggestions:",
        "- id: S1",
        "  kind: question",
        "  text: Is cost reported?",
        "  answer_type: yes_no",
        "- id: S2",
        "  kind: exclusion",
        "  text: Only a model card",
        "  answer_type: text",
      ].join("\n"),
    );
    expect(view?.questions.map((q) => q.id)).toEqual(["Q1"]);
    expect(view?.suggestions).toEqual([
      { id: "S1", kind: "question", text: "Is cost reported?", answerType: "yes_no", categories: [] },
      { id: "S2", kind: "exclusion", text: "Only a model card", answerType: "text", categories: [] },
    ]);
  });
});

describe("research questions", () => {
  it("reads the research questions and each question's kind and serves", () => {
    const protocol = readProtocol(
      [
        "review_question: Why?",
        "research_questions:",
        "- id: RQ1",
        "  text: Which benchmarks?",
        "questions:",
        "- id: Q1",
        "  text: Which gaps?",
        "  answer_type: text",
        "  categories: []",
        "  kind: gap",
        "  serves:",
        "  - RQ1",
        "  source: agent",
        "  duplicate_of: null",
      ].join("\n"),
    );
    expect(protocol?.researchQuestions).toEqual([{ id: "RQ1", text: "Which benchmarks?" }]);
    expect(protocol?.questions[0]).toMatchObject({ kind: "gap", serves: ["RQ1"], source: "agent" });
  });
});
