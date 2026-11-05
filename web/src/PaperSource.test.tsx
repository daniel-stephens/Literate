import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PaperSource from "./PaperSource";
import type { AnswerFact } from "./reviewView";

const TEXT = "An early sentence about one thing. Much later a sentence about another.";

const answer = (question_id: string, quote: string): AnswerFact => ({
  paper_id: "a",
  question_id,
  answer: "x",
  found: true,
  quote,
  page: 1,
  quote_check: "exact",
  by: "review-agent",
  verified_by: null,
  source: "agent",
});

const FIRST = answer("Q1", "An early sentence about one thing.");
const SECOND = answer("Q2", "Much later a sentence about another.");
const PAPER = { id: "a", title: "Paper a" };

const source = (shown: AnswerFact) => (
  <PaperSource slug="demo" paper={PAPER} answer={shown} canTake named onTake={() => {}} />
);

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ pages: [{ page: 1, text: TEXT }] }), { status: 200 })),
  );
  // the pane at the top of the window; a mark as far down as its text is in the page
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const top = this.tagName === "MARK" ? (this.textContent?.startsWith("Much") ? 900 : 100) : 0;
    return { top, height: 20, bottom: top + 20, left: 0, right: 0, width: 0, x: 0, y: top, toJSON: () => ({}) };
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("PaperSource", () => {
  it("brings a second quote on the same page into view, in the text pane alone", async () => {
    const page = vi.fn();
    Element.prototype.scrollIntoView = page;
    const { rerender, container } = render(source(FIRST));
    await screen.findByText("An early sentence about one thing.", { selector: "mark" });
    const pane = container.querySelector(".page-text") as HTMLElement;
    const first = pane.scrollTop;
    rerender(source(SECOND));
    await screen.findByText("Much later a sentence about another.", { selector: "mark" });
    expect(pane.scrollTop).toBeGreaterThan(first);
    expect(page).not.toHaveBeenCalled();
  });
});
