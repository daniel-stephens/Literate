import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

const ORIGINAL_SCROLL = Element.prototype.scrollIntoView;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  Element.prototype.scrollIntoView = ORIGINAL_SCROLL; // undefined again where jsdom has none
});

describe("PaperSource", () => {
  it("brings a second quote on the same page into view, in the text pane alone", async () => {
    Element.prototype.scrollIntoView ??= () => {}; // jsdom has none; afterEach puts the original back
    const page = vi.spyOn(Element.prototype, "scrollIntoView");
    const { rerender, container } = render(source(FIRST));
    await screen.findByText("An early sentence about one thing.", { selector: "mark" });
    const pane = container.querySelector(".page-text") as HTMLElement;
    const first = pane.scrollTop;
    rerender(source(SECOND));
    await screen.findByText("Much later a sentence about another.", { selector: "mark" });
    expect(pane.scrollTop).toBeGreaterThan(first);
    expect(page).not.toHaveBeenCalled();
  });

  it("keeps a page turned by hand for the same answer, also when a reload rebuilds it, and leaves it for another", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ pages: [{ page: 1, text: TEXT }, { page: 2, text: "Page two text." }] }), { status: 200 }),
      ),
    );
    const { rerender } = render(source(FIRST));
    await screen.findByText("An early sentence about one thing.", { selector: "mark" });
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    rerender(source({ ...FIRST })); // equal, new object, as a reload gives
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    rerender(source(SECOND));
    expect(await screen.findByText("Page 1 of 2")).toBeInTheDocument();
    expect(screen.getByText("Much later a sentence about another.", { selector: "mark" })).toBeInTheDocument();
  });

  it("marks nothing and says nothing of a quote when no answer is given (a hidden one)", async () => {
    const { container } = render(<PaperSource slug="demo" paper={PAPER} answer={null} canTake named onTake={() => {}} />);
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
    expect(container.querySelector("mark")).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("takes text selected in the page as a quote on the page shown", async () => {
    const take = vi.fn();
    render(<PaperSource slug="demo" paper={PAPER} answer={FIRST} canTake named onTake={take} />);
    const marked = await screen.findByText("An early sentence about one thing.", { selector: "mark" });
    const range = document.createRange();
    range.selectNodeContents(marked);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    await userEvent.click(screen.getByRole("button", { name: "Use selected text as the quote" }));
    expect(take).toHaveBeenCalledWith("An early sentence about one thing.", 1);
  });

  it("does not carry a page turned by hand from one hidden answer to the next", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(JSON.stringify({ pages: [{ page: 1, text: TEXT }, { page: 2, text: "Page two text." }] }), { status: 200 }),
      ),
    );
    const hidden = (choice: string) => (
      <PaperSource slug="demo" paper={PAPER} answer={null} choice={choice} canTake named onTake={() => {}} />
    );
    const { rerender } = render(hidden("Q1"));
    await screen.findByText("Page 1 of 2");
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    rerender(hidden("Q1"));
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    rerender(hidden("Q2"));
    expect(screen.getByText("Page 1 of 2")).toBeInTheDocument();
  });
});
