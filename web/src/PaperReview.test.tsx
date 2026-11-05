import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PaperReview from "./PaperReview";
import type { Cell, ReviewRow } from "./reviewView";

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
};

const row = (id: string): ReviewRow => ({
  paper: { id, title: `Paper ${id}` },
  cells: [cell],
  inSample: false,
  needsYou: false,
  failed: false,
  hasNote: false,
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
  });

  it("holds the paper while a save is on its way, so a refusal is seen beside its answer", () => {
    render(workspace({ busy: true }));
    const nav = screen.getByRole("navigation", { name: "Papers" });
    expect(within(nav).getByRole("combobox", { name: "Paper" })).toBeDisabled();
    expect(within(nav).getByRole("button", { name: "Next →" })).toBeDisabled();
  });
});
