import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PaperReview from "./PaperReview";
import type { Cell, ReviewRow } from "../../reviewView";

const cell: Cell = {
  question: { id: "Q1", text: "Which benchmark?", answer_type: "text", categories: [] },
  answer: {
    paper_id: "a",
    question_id: "Q1",
    answer: "LongBench",
    found: true,
    quote: "We introduce LongBench",
    page: 1,
    quote_check: "exact",
    by: "review-agent",
    verified_by: null,
    source: "agent",
  },
  needsYou: false,
  failed: false,
  blind: false,
  again: false,
};

const row = (id: string): ReviewRow => ({
  paper: { id, title: `Paper ${id}` },
  cells: [cell],
  inSample: false,
  needsYou: false,
  failed: false,
  hasNote: false,
  chatWithheld: false,
});

const ROWS = [row("a"), row("b")];

function workspace(changes: { editable?: boolean; busy?: boolean } = {}) {
  return (
    <PaperReview
      rows={ROWS}
      slug="demo"
      person="dana"
      editable={changes.editable ?? true}
      named
      busy={changes.busy ?? false}
      onVerify={async () => null}
      onSave={async () => null}
    />
  );
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      new Response(JSON.stringify(url.endsWith("/pages") ? { pages: [] } : { text: null }), { status: 200 }),
    ),
  );
});

afterEach(() => vi.unstubAllGlobals());

describe("PaperReview", () => {
  it("lets the person move on when the review is approved during an open edit", async () => {
    const { rerender } = render(workspace());
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const picker = screen.getByRole("combobox", { name: "Paper" });
    expect(picker).toBeDisabled();
    rerender(workspace({ editable: false }));
    expect(screen.queryByRole("button", { name: "Save my answer" })).toBeNull();
    expect(picker).toBeEnabled();
    expect(screen.queryByText(/Save or cancel your edit/)).toBeNull();
    rerender(workspace({ editable: true })); // reopened in place: the old edit is gone
    expect(screen.queryByRole("button", { name: "Save my answer" })).toBeNull();
    expect(screen.getByRole("button", { name: "Edit" })).toBeEnabled();
  });

  it("asks again for a person's earlier answer, hidden until given, and starts the new one empty", async () => {
    const earlier: Cell = {
      ...cell,
      answer: { ...cell.answer!, answer: "Earlier", by: "dana", source: "person" },
      needsYou: true,
      blind: true,
      again: true,
    };
    render(
      <PaperReview
        rows={[{ ...row("a"), cells: [earlier], inSample: true, needsYou: true }]}
        slug="demo"
        person="dana"
        editable
        named
        busy={false}
        onVerify={async () => null}
        onSave={async () => null}
      />,
    );
    expect(await screen.findByText(/Answer this again\. The earlier answer was given under another version/)).toBeInTheDocument();
    expect(screen.queryByText(/The agent's answer is hidden/)).toBeNull();
    expect(screen.queryByText("Earlier")).toBeNull();
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    expect(screen.getByText("0 of 1 checked")).toBeInTheDocument(); // not counted until given again
    await userEvent.click(screen.getByRole("button", { name: "Answer it yourself" }));
    expect(screen.getByLabelText("Answer")).toHaveValue("");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Show the earlier answer" }));
    expect(screen.getByText("Earlier")).toBeInTheDocument();
  });

  it("lists what needs the person first, and keeps every place when a save changes a paper's state (#1013)", async () => {
    const at = (id: string, more: Partial<Cell> = {}): ReviewRow => ({ ...row(id), cells: [{ ...cell, ...more }], needsYou: more.needsYou ?? false });
    const list = () => within(screen.getByRole("region", { name: "Paper list" })).getAllByRole("button").map((b) => b.textContent);
    const show = (rows: ReviewRow[]) => (
      <PaperReview rows={rows} slug="demo" person="dana" editable named busy={false} onVerify={async () => null} onSave={async () => null} />
    );
    const { rerender } = render(show([at("a"), at("b", { needsYou: true }), at("c", { needsYou: true })]));
    expect(list()).toEqual(["Paper b1 to check", "Paper c1 to check", "Paper aAnswered by the agent"]);
    const mine: Partial<Cell> = { answer: { ...cell.answer!, source: "person", verified_by: "dana" } };
    rerender(show([at("a"), at("b", mine), at("c", { needsYou: true })]));
    expect(list()).toEqual(["Paper bChecked by dana", "Paper c1 to check", "Paper aAnswered by the agent"]);
    await userEvent.click(screen.getByRole("button", { name: /^Paper c/ }));
    expect(screen.getByRole("region", { name: "Answers for Paper c" })).toBeInTheDocument();
    // a run ended: a paper that starts to need the person comes to the top
    rerender(show([at("a", { needsYou: true }), at("b", mine), at("c", { needsYou: true })]));
    expect(list().map((words) => words?.slice(0, 7))).toEqual(["Paper a", "Paper c", "Paper b"]);
    expect(screen.getByRole("region", { name: "Answers for Paper c" })).toBeInTheDocument();
    // and so does one that was checked and needs them again
    rerender(show([at("a", { needsYou: true }), at("b", { needsYou: true }), at("c", { needsYou: true })]));
    expect(list().map((words) => words?.slice(0, 7))).toEqual(["Paper a", "Paper b", "Paper c"]);
    rerender(show([at("a", { needsYou: true }), at("b", mine), at("c")]));
    rerender(show([at("a"), at("b", mine), at("c", { needsYou: true })]));
    expect(list().map((words) => words?.slice(0, 7))).toEqual(["Paper c", "Paper a", "Paper b"]);
  });

  it("brings the paper in hand into the list's view when the list comes on screen (#1013)", () => {
    let grown = () => {};
    vi.stubGlobal("ResizeObserver", class {
      constructor(tell: () => void) {
        grown = tell;
      }
      observe() {}
      disconnect() {}
    });
    let height = 0; // the list is not on screen: the chat takes its room
    const rect = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const top = this.getAttribute("aria-current") === "true" && height > 0 ? 300 : 0;
      const size = height === 0 ? 0 : this.tagName === "UL" ? height : 60;
      return { top, bottom: top + size, height: size, left: 0, right: 0, width: 0, x: 0, y: top, toJSON: () => null };
    });
    render(workspace());
    const list = screen.getByRole("region", { name: "Paper list" }).querySelector("ul") as HTMLElement;
    expect(list.scrollTop).toBe(0);
    height = 200;
    grown();
    expect(list.scrollTop).toBe(160);
    list.scrollTop = 0; // scrolled by the person: a later change of size leaves it
    height = 220;
    grown();
    expect(list.scrollTop).toBe(0);
    rect.mockRestore();
  });

  it("holds the paper while a save is on its way, so a refusal is seen beside its answer", () => {
    render(workspace({ busy: true }));
    const nav = screen.getByRole("navigation", { name: "Papers" });
    expect(within(nav).getByRole("combobox", { name: "Paper" })).toBeDisabled();
    expect(within(nav).getByRole("button", { name: "Next →" })).toBeDisabled();
  });
});
