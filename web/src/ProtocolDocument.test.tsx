import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import ProtocolDocument from "./ProtocolDocument";

const TEXT = [
  "review_question: Why?",
  "questions:",
  "- id: Q1",
  "  text: How?",
  "  answer_type: text",
  "suggestions:",
  "- id: S1",
  "  kind: question",
  "  text: Is cost reported?",
  "  answer_type: yes_no",
  "- id: S2",
  "  kind: exclusion",
  "  text: Only a model card",
  "  answer_type: text",
].join("\n");

describe("ProtocolDocument suggestions", () => {
  it("shows suggested additions apart from the questions, with + Add that passes the id", async () => {
    const onAdd = vi.fn();
    render(<ProtocolDocument title="Protocol" version={1} text={TEXT} onAddSuggestion={onAdd} />);
    const section = screen.getByRole("region", { name: "Suggested additions" });
    expect(section).toHaveTextContent("Is cost reported?");
    expect(screen.getAllByRole("listitem").filter((li) => li.textContent?.includes("Is cost reported?"))).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Add: Only a model card" }));
    expect(onAdd).toHaveBeenCalledWith("S2");
  });

  it("has no + Add when the draft is not awaiting review, and says when they can be added", () => {
    render(<ProtocolDocument title="Protocol" version={1} text={TEXT} />);
    expect(screen.queryByRole("button", { name: /^Add:/ })).not.toBeInTheDocument();
    expect(screen.getByText(/can be added while the draft awaits your review/)).toBeInTheDocument();
  });
});

// PyYAML's form of a protocol with research questions (protocol_to_yaml)
const MAPPED = [
  "review_question: How are LLMs evaluated on long documents?",
  "research_questions:",
  "- id: RQ1",
  "  text: Which benchmarks are used?",
  "- id: RQ2",
  "  text: What is left untested?",
  "- id: RQ3",
  "  text: Who funds the work?",
  "questions:",
  "- id: Q1",
  "  text: Which benchmark is used?",
  "  answer_type: text",
  "  categories: []",
  "  kind: extract",
  "  serves:",
  "  - RQ1",
  "  - RQ2",
  "  source: agent",
  "  duplicate_of: null",
  "- id: Q2",
  "  text: Which document lengths are never tested?",
  "  answer_type: text",
  "  categories: []",
  "  kind: gap",
  "  serves:",
  "  - RQ2",
  "  source: agent",
  "  duplicate_of: null",
].join("\n");

describe("ProtocolDocument research questions", () => {
  it("lists the research questions with the questions answering each", () => {
    render(<ProtocolDocument title="Protocol" version={2} text={MAPPED} />);
    const research = screen.getByRole("region", { name: "Research questions" });
    const items = within(research).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("RQ1Which benchmarks are used?Answered by Q1");
    expect(items[1]).toHaveTextContent("Answered by Q1, Q2");
    expect(items[2]).toHaveTextContent("No question answers this yet");
  });

  it("names a question without an id by its text", () => {
    const text = MAPPED.replace("- id: Q2\n  text: Which document lengths", "- text: Which document lengths");
    render(<ProtocolDocument title="Protocol" version={2} text={text} />);
    const research = screen.getByRole("region", { name: "Research questions" });
    expect(within(research).getAllByRole("listitem")[1]).toHaveTextContent(
      "Answered by Q1, Which document lengths are never tested?",
    );
  });

  it("lists extract and gap questions apart, each with what it serves", () => {
    render(<ProtocolDocument title="Protocol" version={2} text={MAPPED} />);
    const extract = screen.getByRole("region", { name: "Questions to answer from each paper" });
    const gap = screen.getByRole("region", { name: "Gap questions, answered across the papers" });
    expect(extract).toHaveTextContent("Which benchmark is used?");
    expect(extract).toHaveTextContent("Serves RQ1, RQ2");
    expect(extract).not.toHaveTextContent("never tested");
    expect(gap).toHaveTextContent("Which document lengths are never tested?");
    expect(gap).toHaveTextContent("Serves RQ2");
  });

  it("looks as before without research or gap questions", () => {
    render(<ProtocolDocument title="Protocol" version={1} text={TEXT} />);
    expect(screen.queryByRole("region", { name: "Research questions" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /Gap questions/ })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Questions to answer from each paper" })).toHaveTextContent("How?");
    expect(screen.queryByText(/^Serves/)).not.toBeInTheDocument();
  });
});
