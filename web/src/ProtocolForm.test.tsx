import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import ProtocolForm from "./ProtocolForm";
import type { ProtocolData } from "./protocolEdits";

const START: ProtocolData = {
  review_question: "Why?",
  research_questions: [{ id: "RQ1", text: "First" }],
  questions: [
    { id: "Q1", text: "Which?", answer_type: "text", categories: [], kind: "extract", serves: [] },
    { id: "Q2", text: "What is missing?", answer_type: "text", categories: [], kind: "gap", serves: ["RQ1"] },
  ],
  inclusion: [],
  exclusion: [],
};

function renderForm(onSave = vi.fn(), extra: Partial<Parameters<typeof ProtocolForm>[0]> = {}) {
  render(
    <ProtocolForm
      initial={START}
      initialText={"review_question: Why?\n"}
      title="Edit the protocol"
      saveLabel="Save"
      disabled={false}
      onSave={onSave}
      onCancel={() => {}}
      {...extra}
    />,
  );
  return onSave;
}

const saved = (onSave: ReturnType<typeof vi.fn>) => JSON.parse(onSave.mock.calls[0][0] as string) as ProtocolData;

describe("ProtocolForm", () => {
  it("edits a question's kind, answer type, categories and research questions", async () => {
    const onSave = renderForm();
    await userEvent.selectOptions(screen.getByLabelText("Q1 answer type"), "category");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled(); // a category question needs two categories
    await userEvent.type(screen.getByLabelText("Q1 categories"), "open{Enter}closed");
    await userEvent.click(screen.getByRole("checkbox", { name: "Q1 serves RQ1" }));
    expect(screen.getByLabelText("Q2 answer type")).toBeDisabled(); // a gap question is text
    await userEvent.selectOptions(screen.getByLabelText("Q2 kind"), "extract");
    expect(screen.getByLabelText("Q2 answer type")).toBeEnabled();
    await userEvent.click(save);
    expect(saved(onSave).questions[0]).toMatchObject({
      answer_type: "category",
      categories: ["open", "closed"],
      serves: ["RQ1"],
    });
    expect(saved(onSave).questions[1]).toMatchObject({ kind: "extract" });
  });

  it("makes a category question a gap question answered as text", async () => {
    const onSave = renderForm();
    await userEvent.selectOptions(screen.getByLabelText("Q1 answer type"), "category");
    await userEvent.type(screen.getByLabelText("Q1 categories"), "open{Enter}closed");
    await userEvent.selectOptions(screen.getByLabelText("Q1 kind"), "gap");
    expect(screen.queryByLabelText("Q1 categories")).toBeNull();
    // the form keeps an extract question (problems() needs one): Q2 becomes one
    await userEvent.selectOptions(screen.getByLabelText("Q2 kind"), "extract");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(saved(onSave).questions[0]).toMatchObject({ kind: "gap", answer_type: "text", categories: [] });
  });

  it("reads hand-written JSON with missing fields back into the form", async () => {
    const onSave = renderForm();
    await userEvent.click(screen.getByRole("button", { name: "Edit as text" }));
    const area = screen.getByLabelText("Protocol text");
    const json = JSON.stringify({ ...START, questions: [...START.questions, { id: "Q3", text: "Added by hand" }] });
    await userEvent.clear(area);
    await userEvent.click(area);
    await userEvent.paste(json);
    await userEvent.click(screen.getByRole("button", { name: "Edit with the form" }));
    expect(screen.getByLabelText("Q3 text")).toHaveValue("Added by hand");
    expect(screen.getByRole("checkbox", { name: "Q3 serves RQ1" })).not.toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(saved(onSave).questions[2]).toMatchObject({ id: "Q3", kind: "extract", answer_type: "text", serves: [] });
  });

  it("opened as text, the form stays closed until the text is JSON", async () => {
    render(
      <ProtocolForm
        initial={START}
        initialText={"review_question: [unreadable\n"}
        startAsText
        title="Edit"
        saveLabel="Save"
        disabled={false}
        onSave={() => {}}
        onCancel={() => {}}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Edit with the form" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Save this text as it is");
    expect(screen.getByLabelText("Protocol text")).toHaveValue("review_question: [unreadable\n");
  });

  it("reorders and removes, keeping ids", async () => {
    const onSave = renderForm();
    await userEvent.click(screen.getByRole("button", { name: "Move Q2 up" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove RQ1" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const p = saved(onSave);
    expect(p.questions.map((q) => q.id)).toEqual(["Q2", "Q1"]);
    expect(p.research_questions).toEqual([]);
    expect(p.questions[0].serves).toEqual([]);
  });

  it("switches to text and back, carrying JSON edits", async () => {
    const onSave = renderForm();
    await userEvent.click(screen.getByRole("button", { name: "Edit as text" }));
    expect(screen.getByLabelText("Protocol text")).toHaveValue("review_question: Why?\n"); // the file as stored
    await userEvent.click(screen.getByRole("button", { name: "Edit with the form" }));
    await userEvent.type(screen.getByLabelText("Q1 text"), " Really");
    await userEvent.click(screen.getByRole("button", { name: "Edit as text" }));
    const area = screen.getByLabelText("Protocol text");
    const json = JSON.parse((area as HTMLTextAreaElement).value) as ProtocolData;
    expect(json.questions[0].text).toBe("Which? Really"); // the form's edits, as JSON
    await userEvent.clear(area);
    await userEvent.type(area, "not: [[json");
    await userEvent.click(screen.getByRole("button", { name: "Edit with the form" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Save this text as it is");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onSave).toHaveBeenCalledWith("not: [json");
  });

  it("never gives a new item the id of one removed in this edit", async () => {
    const onSave = renderForm();
    await userEvent.click(screen.getByRole("button", { name: "Remove Q2" }));
    await userEvent.click(screen.getByRole("button", { name: "Add a question" }));
    await userEvent.type(screen.getByLabelText("Q3 text"), "A new one");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(saved(onSave).questions.map((q) => q.id)).toEqual(["Q1", "Q3"]);
  });

  it("needs a change when asked to, in the form and as text", async () => {
    renderForm(vi.fn(), { needsChange: true });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Edit as text" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled(); // the stored text, untouched
    await userEvent.type(screen.getByLabelText("Protocol text"), "# note");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" })); // (the caller closes the form)
  });

  it("a form change carried to text can be saved", async () => {
    renderForm(vi.fn(), { needsChange: true });
    await userEvent.type(screen.getByLabelText("RQ1 text"), "!");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Edit as text" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled(); // the form's JSON, changed
  });
});
