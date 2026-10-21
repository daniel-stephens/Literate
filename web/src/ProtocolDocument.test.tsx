import { render, screen } from "@testing-library/react";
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
