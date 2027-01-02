import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { tabStops } from "../../components/focus";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReviewPage from "./ReviewPage";
import App from "../../App";
import StageView from "../../StageView";
import type { ProjectStatus } from "../../api";
import { OWN_MODEL_NEEDED } from "../../access";
import { withoutModelConnection } from "../../runHeld.testing";

function status(state: ProjectStatus["status"], role?: ProjectStatus["role"]): ProjectStatus {
  return {
    role,
    slug: "demo",
    name: "Demo review",
    review_type: "scoping",
    settings_bundle: "scoping",
    protocol_version: 1,
    checkpoint: "review",
    status: state,
    done: false,
    papers: 2,
    decisions: 2,
    answers: 0,
    spent_usd: 0,
    send_back_notes: [],
  };
}

const QUESTIONS = [
  { id: "Q1", text: "Which benchmark is used?", answer_type: "text", categories: [] },
  { id: "Q2", text: "Which task family?", answer_type: "category", categories: ["QA", "Other"] },
];

const LIBRARY = [
  { id: "p-long", title: "LongBench paper", has_pdf: true, has_text: true },
  { id: "p-two", title: "Second paper", has_pdf: true, has_text: true },
];

const PAGES = {
  "p-long": [
    { page: 1, text: "We introduce LongBench, a benchmark\nfor long-context understanding." },
    { page: 2, text: "Tasks include QA and summarisation." },
  ],
  "p-two": [{ page: 1, text: "A second benchmark for retrieval." }],
};

const answer = (paper_id: string, question_id: string, changes: Record<string, unknown> = {}) => ({
  paper_id,
  question_id,
  answer: "LongBench",
  found: true,
  quote: "We introduce LongBench, a benchmark for long-context",
  page: 1,
  quote_check: "exact",
  by: "review-agent",
  verified_by: null,
  protocol_version: 1,
  source: "agent",
  ...changes,
});

const ANSWERED = {
  slug: "demo",
  checkpoint: "review",
  questions: QUESTIONS,
  included: ["p-long", "p-two"],
  answers: [
    answer("p-long", "Q1"),
    answer("p-long", "Q2", { answer: "QA", quote: "Tasks include QA", page: 3, quote_check: "wrong_page" }),
    answer("p-two", "Q1", { answer: "made up", quote: "a claim of 99% accuracy", quote_check: "not_found" }),
    answer("p-two", "Q2", { answer: "Other", found: true, quote: "for retrieval", quote_check: "exact", source: "person", by: "dana", verified_by: "dana" }),
  ],
  calibration: { sample: ["p-long"], unchecked: [], unanswered: [], compared: 2, agreement: 1 },
  checks_due: ["p-long Q2", "p-two Q1"],
  notes: [],
};

type Call = { method: string; path: string; body: unknown };

function server(state: ProjectStatus["status"], draft: unknown, routes: Record<string, unknown> = {}, role?: ProjectStatus["role"], library: { id: string; title: string }[] = LIBRARY) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "/projects/demo") return json(status(state, role));
      if (method === "GET" && path === "/projects/demo/checkpoints/review") return json(draft);
      if (method === "GET" && path === "/projects/demo/papers") return json({ papers: library });
      const pages = /^\/projects\/demo\/papers\/([^/]+)\/pages$/.exec(path);
      if (pages) return json({ paper_id: pages[1], pages: PAGES[pages[1] as keyof typeof PAGES] });
      const note = /^\/projects\/demo\/notes\/([^/]+)$/.exec(path);
      if (method === "GET" && note) return json({ paper_id: note[1], text: note[1] === "p-long" ? "Check table 3\n" : null });
      if (path === "/config") return json({ runtimes: [], connectors: [], problems: [] });
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (path === "/config/llm/check") return json({ runtime: null, active: true, reason: null, model: null, model_listed: null, models: [], base_url: null, ms: 1 });
      const key = `${method} ${path}`;
      if (key in routes) return json(routes[key]);
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  vi.restoreAllMocks();
});

async function open(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  return screen.findByRole("region", { name: "Answers" });
}

async function openCell(name: RegExp) {
  await userEvent.click(screen.getByRole("button", { name }));
  return screen.findByRole("dialog");
}

// the table's tests: the view this browser last chose
const showTable = () => localStorage.setItem("literate.review.layout", "table");

describe("Review page", () => {
  beforeEach(showTable);

  it("replaces the terminal commands with the grid: a row per paper, a column per question", async () => {
    server("awaiting_review", ANSWERED);
    const grid = await open();
    expect(screen.queryByText(/Continue in the terminal/)).not.toBeInTheDocument();
    expect(within(grid).getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Paper",
      "Q1Which benchmark is used?",
      "Q2Which task family?",
    ]);
    // both rows need you and both have a failed quote check, so they are in title order
    expect(within(grid).getAllByRole("rowheader").map((h) => h.querySelector(".queue-title")?.textContent)).toEqual([
      "LongBench paper",
      "Second paper",
    ]);
    expect(within(grid).getByRole("button", { name: "Q1 for Second paper, needs your check" })).toHaveTextContent("Not found");
    expect(within(grid).getByRole("button", { name: "Q2 for Second paper" })).toHaveTextContent("✓ dana");
  });

  it("keeps the answers on screen when a reload fails, says why, and clears it on the next one", async () => {
    // the page loads with useLoad: a failed reload keeps what is shown
    server("awaiting_review", ANSWERED);
    const show = (revision: number) => (
      <ReviewPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
    );
    const { rerender } = render(show(0));
    await screen.findByRole("region", { name: "Answers" });
    const good = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) =>
      String(url).endsWith("/projects/demo/checkpoints/review")
        ? new Response(JSON.stringify({ detail: "the database is away" }), { status: 503 })
        : good(url, init),
    ));
    rerender(show(1));
    expect(await screen.findByRole("alert")).toHaveTextContent("the database is away");
    expect(screen.getByRole("region", { name: "Answers" })).toBeInTheDocument();
    vi.stubGlobal("fetch", good);
    rerender(show(2));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getByRole("region", { name: "Answers" })).toBeInTheDocument();
  });

  it("filters rows with the chips", async () => {
    server("awaiting_review", { ...ANSWERED, checks_due: ["p-two Q1"] });
    const grid = await open();
    expect(within(grid).getByRole("button", { name: "Needs you 1" })).toHaveAttribute("aria-pressed", "true");
    expect(within(grid).getAllByRole("rowheader")).toHaveLength(1);
    await userEvent.click(within(grid).getByRole("button", { name: "Failed quote checks 2" }));
    expect(within(grid).getAllByRole("rowheader")).toHaveLength(2);
    await userEvent.click(within(grid).getByRole("button", { name: "Calibration 1" }));
    expect(within(grid).getAllByRole("rowheader")).toHaveLength(1);
  });

  it("opens a cell at the cited page with the quote highlighted", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    await userEvent.click(screen.getByRole("button", { name: "All 2" }));
    const panel = await openCell(/^Q1 for LongBench paper/);
    expect(await within(panel).findByText("The quote is highlighted below.")).toBeInTheDocument();
    const mark = panel.querySelector("mark");
    expect(mark?.textContent).toBe("We introduce LongBench, a benchmark\nfor long-context");
    expect(within(panel).getByText(/Page 1 of 2/)).toBeInTheDocument();
    expect(within(panel).getByText("Exact")).toBeInTheDocument();
  });

  it("finds a quote on the page next to the cited one, and says when it finds none", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    let panel = await openCell(/^Q2 for LongBench paper/);
    expect(await within(panel).findByText("Found on page 2, not the cited page 3.")).toBeInTheDocument();
    expect(panel.querySelector("mark")?.textContent).toBe("Tasks include QA");
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    panel = await openCell(/^Q1 for Second paper/);
    expect(await within(panel).findByText(/could not be found on page 1 or the pages next to it/)).toBeInTheDocument();
    expect(panel.querySelector("mark")).toBeNull();
  });

  it("hides the agent's calibration answers until the person answers or asks to see them", async () => {
    const calls = server("awaiting_review", { ...ANSWERED, calibration: { ...ANSWERED.calibration, unchecked: ["p-long"] } });
    await open();
    expect(screen.getByRole("button", { name: /^Q1 for LongBench paper/ })).toHaveTextContent("Hidden until you answer");
    const panel = await openCell(/^Q1 for LongBench paper/);
    await within(panel).findByText(/A second|We introduce/); // the page text loaded
    expect(within(panel).queryByText("LongBench", { selector: ".answer-text" })).not.toBeInTheDocument();
    expect(panel.querySelector("mark")).toBeNull(); // the highlight would give the quote away
    expect(within(panel).queryByRole("button", { name: /Verify/ })).not.toBeInTheDocument();
    await userEvent.keyboard("v");
    expect(calls.some((c) => c.path.endsWith("/answers/verify"))).toBe(false);
    await userEvent.click(within(panel).getByRole("button", { name: "Answer it yourself" }));
    expect(within(panel).getByLabelText("Answer")).toHaveValue(""); // not the agent's
    await userEvent.click(within(panel).getByRole("button", { name: "Cancel" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Show the agent's answer" }));
    expect(within(panel).getByText("LongBench", { selector: ".answer-text" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: /Verify/ })).toBeEnabled();
  });

  it("asks again for a person's answer given under another line of versions", async () => {
    const earlier = answer("p-long", "Q1", { answer: "Earlier", source: "person", by: "dana", verified_by: null, protocol_version: 2 });
    const draft = {
      ...ANSWERED,
      answers: [earlier, ...ANSWERED.answers.slice(1)],
      calibration: { ...ANSWERED.calibration, unchecked: ["p-long"], again: ["p-long Q1"] },
    };
    server("awaiting_review", draft);
    await open();
    const cell = screen.getByRole("button", { name: /^Q1 for LongBench paper, needs your check/ });
    expect(cell).toHaveTextContent("Hidden until you answer"); // not "✓ dana", which looked finished
    const panel = await openCell(/^Q1 for LongBench paper/);
    expect(within(panel).getByText(/Answer this again\. The earlier answer was given under another version/)).toBeInTheDocument();
    expect(within(panel).queryByText("Earlier", { selector: ".answer-text" })).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Answer it yourself" }));
    expect(within(panel).getByLabelText("Answer")).toHaveValue(""); // a fresh answer, not the carried one
    await userEvent.click(within(panel).getByRole("button", { name: "Cancel" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Show the earlier answer" }));
    expect(within(panel).getByText("Earlier", { selector: ".answer-text" })).toBeInTheDocument();
  });

  it("verifies with v, then opens the next answer that needs the person", async () => {
    const calls = server("awaiting_review", ANSWERED, { "POST /projects/demo/answers/verify": { recorded: {} } });
    await open();
    await openCell(/^Q1 for Second paper/);
    await userEvent.keyboard("v");
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/projects/demo/answers/verify")?.body).toEqual({ by: "dana", paper: "p-two", question: "Q1" }),
    );
    expect(await screen.findByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
  });

  it("leaves another answer's panel alone when a check returns after the person moved to it (#770)", async () => {
    const calls = server("awaiting_review", ANSWERED, { "POST /projects/demo/answers/verify": { recorded: {} } });
    // the check's answer is held back until the person has opened another answer
    const base = vi.mocked(fetch).getMockImplementation()!;
    let release = () => {};
    let asked = false;
    const held = new Promise<void>((resolve) => (release = resolve));
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/answers/verify")) {
        asked = true;
        await held;
      }
      return base(url, init);
    });
    const grid = await open();
    const first = await openCell(/^Q1 for Second paper/);
    await userEvent.click(within(first).getByRole("button", { name: /^Verify/ }));
    await waitFor(() => expect(asked).toBe(true));
    fireEvent.click(within(grid).getByRole("button", { name: "Q2 for Second paper" })); // the panel covers the grid
    const second = await screen.findByRole("dialog", { name: /^Q2 for Second paper/ });
    // the person starts an answer of their own there: a form, with a quote from the page and more
    // typed after it ("Correct" waits for the check; taking selected text as the quote does not)
    // the page's line is split here, as this answer's own quote ("for retrieval") is marked in it
    const text = await within(second).findByText("A second benchmark");
    const range = document.createRange();
    range.setStart(text.firstChild!, 2);
    range.setEnd(text.firstChild!, 18);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    await userEvent.click(within(second).getByRole("button", { name: "Use selected text as the quote" }));
    const form = within(second).getByRole("form", { name: "Your answer" });
    await userEvent.type(within(form).getByLabelText("Quote"), " and more");
    const reads = () => calls.filter((c) => c.path === "/projects/demo/checkpoints/review").length;
    const before = reads();
    release();
    // the check is recorded (the page reads the answers again, once more than before the release) ...
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    // ... and the person is still where they went, with what they were typing: not moved on to the next
    // answer that needs them, and their form not closed by the late answer
    const still = screen.getByRole("dialog", { name: /^Q2 for Second paper/ });
    expect(screen.queryByRole("dialog", { name: /^Q2 for LongBench paper/ })).not.toBeInTheDocument();
    const kept = within(still).getByRole("form", { name: "Your answer" });
    expect(within(kept).getByLabelText("Quote")).toHaveValue("second benchmark and more");
  });

  it("corrects an answer with the listed categories, a quote and a page", async () => {
    const calls = server("awaiting_review", ANSWERED, { "POST /projects/demo/answers": { recorded: [{ quote_check: "exact" }] } });
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Correct" }));
    const form = within(panel).getByRole("form", { name: "Your answer" });
    expect(within(form).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose…", "QA", "Other"]);
    await userEvent.selectOptions(within(form).getByLabelText("Answer"), "Other");
    await userEvent.clear(within(form).getByLabelText("Page"));
    await userEvent.type(within(form).getByLabelText("Page"), "2");
    await userEvent.click(within(form).getByRole("button", { name: "Save my answer" }));
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/projects/demo/answers")?.body).toEqual({
        by: "dana",
        rows: [{ paper: "p-long", question: "Q2", found: true, answer: "Other", quote: "Tasks include QA", page: 2 }],
      }),
    );
  });

  it("takes the text selected in the page as the quote", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q1 for Second paper/);
    const text = await within(panel).findByText("A second benchmark for retrieval.");
    const range = document.createRange();
    range.setStart(text.firstChild!, 2);
    range.setEnd(text.firstChild!, 18);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    await userEvent.click(within(panel).getByRole("button", { name: "Use selected text as the quote" }));
    const form = within(panel).getByRole("form", { name: "Your answer" });
    expect(within(form).getByLabelText("Quote")).toHaveValue("second benchmark");
    expect(within(form).getByLabelText("Page")).toHaveValue(1);
    expect(within(form).getByLabelText("Answer")).toHaveValue("made up");
  });

  it("records not reported", async () => {
    const calls = server("awaiting_review", ANSWERED, { "POST /projects/demo/answers": { recorded: [{ quote_check: null }] } });
    await open();
    const panel = await openCell(/^Q1 for Second paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Not reported" }));
    await waitFor(() =>
      expect(calls.find((c) => c.path === "/projects/demo/answers")?.body).toEqual({
        by: "dana",
        rows: [{ paper: "p-two", question: "Q1", found: false, answer: "", quote: null, page: null }],
      }),
    );
  });

  it("reads and saves the paper's note", async () => {
    const calls = server("awaiting_review", ANSWERED, { "PUT /projects/demo/notes/p-long": { paper_id: "p-long" } });
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    const note = await within(panel).findByLabelText("Note on this paper");
    expect(note).toHaveValue("Check table 3");
    await userEvent.type(note, " and 4");
    await userEvent.click(within(panel).getByRole("button", { name: "Save note" }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ by: "dana", text: "Check table 3 and 4" }),
    );
    expect(await within(panel).findByText("Saved.")).toBeInTheDocument();
  });

  it("ignores keys while typing, and Escape closes the panel", async () => {
    const calls = server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.type(await within(panel).findByLabelText("Note on this paper"), "v j");
    expect(calls.some((c) => c.path.endsWith("/answers/verify"))).toBe(false);
    expect(screen.getByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}"); // in the note: leaves the field, keeps the panel and the text
    expect(screen.getByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
    expect(within(panel).getByLabelText("Note on this paper")).toHaveValue("Check table 3v j");
    // the note is not saved: Escape asks first (#316), and a second Escape stays
    await userEvent.keyboard("{Escape}");
    const asked = await within(panel).findByRole("alertdialog", { name: "Unsaved work" });
    expect(asked).toHaveTextContent("Your note is not saved.");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(within(panel).queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(within(panel).getByLabelText("Note on this paper")).toHaveValue("Check table 3v j");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(await within(panel).findByRole("button", { name: "Leave without saving" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("asks before Next drops a typed note or an answer being written (#316)", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.type(await within(panel).findByLabelText("Note on this paper"), " again");
    await userEvent.click(within(panel).getByRole("button", { name: "Next →" }));
    // still on this answer, with the text, until the person says
    expect(await within(panel).findByRole("alertdialog")).toHaveTextContent("Your note is not saved.");
    await userEvent.click(within(panel).getByRole("button", { name: "Keep editing" }));
    expect(screen.getByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
    expect(within(panel).getByLabelText("Note on this paper")).toHaveValue("Check table 3 again");
    // an open correction is named too
    await userEvent.click(within(panel).getByRole("button", { name: /Correct|Answer it yourself/ }));
    await userEvent.click(within(panel).getByRole("button", { name: "Next →" }));
    expect(await within(panel).findByRole("alertdialog")).toHaveTextContent("Your answer and your note are not saved.");
    await userEvent.click(within(panel).getByRole("button", { name: "Leave without saving" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /^Q2 for LongBench paper/ })).not.toBeInTheDocument());
  });

  it("moves on without asking when nothing is unsaved", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await within(panel).findByLabelText("Note on this paper");
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("keeps a typed note when the person looks at another stage and comes back (#316)", async () => {
    const calls = server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.type(await within(panel).findByLabelText("Note on this paper"), " again");
    const rail = screen.getByRole("navigation", { name: "Review stages" });
    fireEvent.click(within(rail).getByRole("button", { name: "Gather" })); // the panel covers the rail
    // the page is kept, hidden, and its keys are off: "v" verifies nothing from another stage
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.keyDown(document.body, { key: "v" }); // on the page, as a browser sends it once the field is hidden
    expect(calls.some((c) => c.path.endsWith("/answers/verify"))).toBe(false);
    fireEvent.click(within(rail).getByRole("button", { name: "Review" }));
    const back = await screen.findByRole("dialog", { name: /^Q2 for LongBench paper/ });
    expect(within(back).getByLabelText("Note on this paper")).toHaveValue("Check table 3 again");
  });

  it("keeps an answer being written when the person looks at another stage and comes back (#316)", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Correct" }));
    await userEvent.selectOptions(within(panel).getByLabelText("Answer"), "Other");
    const rail = screen.getByRole("navigation", { name: "Review stages" });
    fireEvent.click(within(rail).getByRole("button", { name: "Gather" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(within(rail).getByRole("button", { name: "Review" }));
    const back = await screen.findByRole("dialog", { name: /^Q2 for LongBench paper/ });
    expect(within(back).getByLabelText("Answer")).toHaveValue("Other");
    expect(within(back).getByLabelText("Quote")).toHaveValue("Tasks include QA");
  });

  it("does not call a saved answer unsaved when it was the last one to check", async () => {
    // review of #754, R1-2: nothing else needs the person, so the panel stays on this answer
    server("awaiting_review", { ...ANSWERED, checks_due: ["p-long Q2"] }, { "POST /projects/demo/answers": { recorded: [{ quote_check: "exact" }] } });
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Correct" }));
    await userEvent.selectOptions(within(panel).getByLabelText("Answer"), "Other");
    await userEvent.click(within(panel).getByRole("button", { name: "Save my answer" }));
    await waitFor(() => expect(within(panel).queryByRole("form", { name: "Your answer" })).not.toBeInTheDocument());
    expect(screen.getByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("stays on the answer after a check while a note typed there is not saved", async () => {
    // review of #754, R1-3: moving on would drop the note with the panel
    const calls = server("awaiting_review", ANSWERED, { "POST /projects/demo/answers/verify": { recorded: {} } });
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.type(await within(panel).findByLabelText("Note on this paper"), " again");
    await userEvent.click(within(panel).getByRole("button", { name: /^Verify/ }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/answers/verify"))).toBe(true));
    await waitFor(() => expect(within(panel).getByRole("button", { name: /^Verify/ })).toBeEnabled()); // the check is done
    expect(screen.getByRole("dialog", { name: /^Q2 for LongBench paper/ })).toBeInTheDocument();
    expect(within(panel).getByLabelText("Note on this paper")).toHaveValue("Check table 3 again");
    // undoing the note frees the panel: nothing is asked on Close
    await userEvent.click(within(panel).getByRole("button", { name: "Undo changes" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("closes on a click on the backdrop, not when a selection ends outside the panel", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q1 for Second paper/);
    const backdrop = panel.parentElement!;
    const text = await within(panel).findByText("A second benchmark for retrieval.");
    fireEvent.mouseDown(text);
    fireEvent.mouseUp(backdrop);
    fireEvent.click(backdrop); // the browser sends the click to the common ancestor
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.mouseDown(backdrop);
    fireEvent.click(backdrop);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it.each([
    ["a calibration paper", { unchecked: ["p-long"] }, [], "1 calibration paper needs your check", false],
    ["a calibration paper and answers", { unchecked: ["p-long"] }, ["p-long Q2", "p-two Q1"], "1 calibration paper and 2 answers need your check", false],
    ["only the agent", { unanswered: ["p-long"] }, [], "No checks due yet", false],
    ["nothing", {}, [], "No checks due", true],
  ])("agrees with what blocks approval when %s waits for the person (#940)", async (_, calibration, checks_due, body, done) => {
    server("awaiting_review", { ...ANSWERED, checks_due, calibration: { ...ANSWERED.calibration, ...calibration } });
    await open();
    const step = screen.getByText("You check").closest("li")!;
    expect(step).toHaveTextContent(body);
    expect(step.classList.contains("done")).toBe(done);
    if (done) expect(screen.getByText("Ready to approve.")).toBeInTheDocument();
    else expect(screen.getByRole("region", { name: "Before you approve" })).toHaveTextContent("1 calibration paper not answered by the agent or not checked by you");
  });

  it("says what still blocks approval", async () => {
    server("awaiting_review", { ...ANSWERED, calibration: { ...ANSWERED.calibration, unchecked: ["p-long"] }, included: ["p-long", "p-two", "p-new"] });
    await open();
    const blockers = screen.getByRole("region", { name: "Before you approve" });
    expect(blockers).toHaveTextContent("1 paper without an answer to every question");
    expect(blockers).toHaveTextContent("1 calibration paper not answered by the agent or not checked by you");
    expect(blockers).toHaveTextContent("2 answers need your check");
    expect(screen.getByRole("button", { name: "Approve the review" })).toBeInTheDocument();
  });

  it("says what is left beside Approve, not in boxes over the work (#964)", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const decision = screen.getByRole("group", { name: "Your decision" });
    expect(within(decision).getByRole("region", { name: "Before you approve" })).toHaveTextContent("2 answers need your check");
    expect(screen.getAllByRole("region", { name: "Before you approve" })).toHaveLength(1);
    expect(screen.queryByRole("region", { name: "Next step" })).toBeNull();
  });

  it("keeps the work's room, and says so, while the answers load (#964)", async () => {
    server("awaiting_review", ANSWERED);
    const sent = vi.mocked(fetch).getMockImplementation()!;
    let arrive = () => {};
    const held = new Promise<void>((resolve) => (arrive = resolve));
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/papers")) await held;
      return sent(url, init);
    });
    render(<StageView slug="demo" person="dana" />);
    const loading = await screen.findByText("Loading the answers…");
    expect(loading.closest(".loading-work")).not.toBeNull();
    expect(screen.getByRole("group", { name: "Your decision" })).toBeInTheDocument(); // the bar is there already
    arrive();
    expect(await screen.findByRole("region", { name: "Answers" })).toBeInTheDocument();
    expect(screen.queryByText("Loading the answers…")).toBeNull();
  });

  it("before there is something to check, says what to do next", async () => {
    server("not_started", { ...ANSWERED, answers: [], checks_due: [], calibration: null });
    await open();
    expect(screen.getByRole("region", { name: "Next step" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Your decision" })).toBeNull();
  });

  it("runs the agent, says to check the calibration answers when it stops for them, and resumes", async () => {
    const calls = server("not_started", { ...ANSWERED, answers: [], checks_due: [], calibration: null }, {
      "POST /projects/demo/checkpoints/review/run": { job_id: "job-1" },
      "GET /projects/demo/jobs/job-1": { job_id: "job-1", state: "done", result: { ok: false, stop_reason: "needs_verification", reason: "needs_verification: p-long" } },
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run the review agent" }));
    expect(await screen.findByText(/The agent answered the calibration papers. Check every answer on the calibration papers \(marked Calibration\), or give it again where asked/, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(calls.some((c) => c.path === "/projects/demo/checkpoints/review/run")).toBe(true);
  });

  it("holds the run, with the reason, when the review has no model connection to run on (#995)", async () => {
    const calls = server("not_started", { ...ANSWERED, answers: [], checks_due: [], calibration: null });
    withoutModelConnection();
    render(<StageView slug="demo" person="dana" />);
    const run = await screen.findByRole("button", { name: "Run the review agent" });
    await waitFor(() => expect(run).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(run).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
  });

  it("submits a review answered by people alone", async () => {
    const people = ANSWERED.answers.map((a) => ({ ...a, source: "person", by: "dana", verified_by: "dana" }));
    const calls = server("not_started", { ...ANSWERED, answers: people, checks_due: [] }, {
      "POST /projects/demo/checkpoints/review/submit": { summary: "ok", status: "awaiting_review" },
    });
    await open();
    await userEvent.click(screen.getByRole("button", { name: "Submit my review" }));
    await waitFor(() => expect(calls.find((c) => c.path === "/projects/demo/checkpoints/review/submit")?.body).toEqual({ by: "dana" }));
  });

  it("lets a read-only member check nothing", async () => {
    server("awaiting_review", ANSWERED);
    asReadOnlyMember();
    await open("rita");
    const panel = await openCell(/^Q1 for Second paper/);
    expect(within(panel).getByRole("button", { name: /Verify/ })).toBeDisabled();
    expect(within(panel).getByRole("button", { name: "Correct" })).toBeDisabled();
    expect(within(panel).getByText(/read-only, so you cannot check answers/)).toBeInTheDocument();
  });
});

describe("Review page, the summary table over the whole window (H9-1c)", () => {
  beforeEach(showTable);

  it("fills the window on Full screen and leaves it on Exit or Esc", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const card = screen.getByRole("region", { name: "Answers" });
    const button = screen.getByRole("button", { name: "Full screen" });
    expect(card).not.toHaveClass("full");
    expect(button).not.toHaveAttribute("aria-pressed"); // the label says the state, once
    await userEvent.click(button);
    expect(card).toHaveClass("full");
    expect(screen.getByRole("button", { name: "Exit full screen" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(card).not.toHaveClass("full");
    await userEvent.click(screen.getByRole("button", { name: "Full screen" }));
    await userEvent.click(screen.getByRole("button", { name: "Exit full screen" }));
    expect(card).not.toHaveClass("full");
  });

  it("closes an open evidence panel on Esc before it leaves full screen", async () => {
    server("awaiting_review", ANSWERED);
    const grid = await open();
    const card = screen.getByRole("region", { name: "Answers" });
    await userEvent.click(screen.getByRole("button", { name: "Full screen" }));
    await userEvent.click(within(grid).getByRole("button", { name: "Q1 for Second paper, needs your check" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(card).toHaveClass("full"); // the panel closed; the table still fills the window
    await userEvent.keyboard("{Escape}");
    expect(card).not.toHaveClass("full");
  });

  it("shows a refused check in the evidence panel, then in the full-screen table, then on the page", async () => {
    // #738 (review of #723): the panel covers the page, so it says the refusal itself
    server("awaiting_review", ANSWERED); // no route for the verify: the server refuses it
    const grid = await open();
    const card = screen.getByRole("region", { name: "Answers" });
    await userEvent.click(screen.getByRole("button", { name: "Full screen" }));
    await userEvent.click(within(grid).getByRole("button", { name: "Q1 for Second paper, needs your check" }));
    const panel = await screen.findByRole("dialog");
    await userEvent.click(within(panel).getByRole("button", { name: /^Verify/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/unexpected|not in this test|404/i);
    expect(panel).toContainElement(alert); // in the panel, and only there
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    // the panel is closed: the message is in the table that fills the window
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(card).toContainElement(screen.getByRole("alert"));
    // out of full screen it is on the page, above the table
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(card).not.toHaveClass("full"));
    expect(card).not.toContainElement(screen.getByRole("alert"));
  });

  it("shows a refused correction beside its open form, and Next leaves it behind", async () => {
    // review of #746, R1-3: no route for the save, so the server refuses it
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q2 for LongBench paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Correct" }));
    const form = within(panel).getByRole("form", { name: "Your answer" });
    await userEvent.selectOptions(within(form).getByLabelText("Answer"), "Other");
    await userEvent.click(within(form).getByRole("button", { name: "Save my answer" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/unexpected/);
    expect(within(panel).getByRole("form", { name: "Your answer" })).toBeInTheDocument(); // the form is still open
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    await userEvent.click(within(panel).getByRole("button", { name: "Next →" }));
    // the answer in the form is not saved, so the panel asks first (#316)
    await userEvent.click(await within(panel).findByRole("button", { name: "Leave without saving" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /^Q2 for LongBench paper/ })).not.toBeInTheDocument());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows a refused Not reported in the panel", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const panel = await openCell(/^Q1 for Second paper/);
    await userEvent.click(within(panel).getByRole("button", { name: "Not reported" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent(/unexpected/);
  });

  it("does not carry a refusal over to another answer's evidence", async () => {
    server("awaiting_review", ANSWERED);
    const grid = await open();
    await userEvent.click(within(grid).getByRole("button", { name: "Q1 for Second paper, needs your check" }));
    const panel = await screen.findByRole("dialog");
    await userEvent.click(within(panel).getByRole("button", { name: /^Verify/ }));
    expect(await within(panel).findByRole("alert")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await userEvent.click(within(grid).getByRole("button", { name: "Q2 for Second paper" }));
    const other = await screen.findByRole("dialog");
    expect(within(other).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("draws only the grid rows near its view in a long review, and gives focus back to the opened cell (H14-3b)", async () => {
    const library = Array.from({ length: 600 }, (_, i) => ({ id: `p-${i}`, title: `Paper ${String(i).padStart(3, "0")}`, has_pdf: true, has_text: true }));
    // every Q1 is due for the person's check, so j steps from paper to paper
    const draft = {
      ...ANSWERED,
      included: library.map((p) => p.id),
      answers: library.map((p) => answer(p.id, "Q1")),
      calibration: { ...ANSWERED.calibration, sample: [] },
      checks_due: library.map((p) => `${p.id} Q1`),
    };
    server("awaiting_review", draft, {}, undefined, library);
    const grid = await open();
    const titles = () => within(grid).queryAllByRole("rowheader").map((th) => th.textContent?.slice(0, 9));
    await waitFor(() => expect(titles().length).toBeGreaterThan(5));
    expect(titles().length).toBeLessThan(100);
    expect(within(grid).getByRole("table")).toHaveAttribute("aria-rowcount", "601");
    // open a cell, scroll far away while the panel is open, close it: the cell is still there for
    // the panel to give focus back to
    const cell = within(grid).getByRole("button", { name: /^Q1 for Paper 002\b/ });
    await userEvent.click(cell);
    await screen.findByRole("dialog");
    // step on to other papers: focus still goes back to the cell the panel was opened from
    await userEvent.keyboard("j");
    await userEvent.keyboard("j");
    expect(screen.getByRole("dialog")).not.toHaveAccessibleName(/Paper 002/); // stepped to another paper
    vi.spyOn(HTMLTableSectionElement.prototype, "getBoundingClientRect").mockReturnValue({ top: -72 * 500 } as DOMRect);
    await act(async () => {
      document.dispatchEvent(new Event("scroll"));
      await new Promise((done) => requestAnimationFrame(() => done(null)));
    });
    expect(titles()).toContain("Paper 500");
    // each drawn row says its place in the whole grid (the header is row 1)
    expect(within(grid).getAllByRole("rowheader").find((th) => th.textContent?.startsWith("Paper 500"))!.closest("tr")).toHaveAttribute("aria-rowindex", "502");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(within(grid).getByRole("button", { name: /^Q1 for Paper 002\b/ })).toHaveFocus();
  });

  it("leaves full screen when the person chooses Paper by paper, and does not come back to it", async () => {
    // review of #723, R1-3
    server("awaiting_review", ANSWERED);
    await open();
    const card = screen.getByRole("region", { name: "Answers" });
    await userEvent.click(screen.getByRole("button", { name: "Full screen" }));
    await userEvent.click(screen.getByRole("button", { name: "Paper by paper" }));
    expect(card).not.toHaveClass("full");
    await userEvent.click(screen.getByRole("button", { name: "Summary table" }));
    expect(card).not.toHaveClass("full");
    expect(screen.getByRole("button", { name: "Full screen" })).toBeInTheDocument();
  });

  it("has no Full screen button paper by paper", async () => {
    localStorage.setItem("literate.review.layout", "papers");
    server("awaiting_review", ANSWERED);
    render(<StageView slug="demo" person="dana" />);
    await screen.findByRole("region", { name: "Answers" });
    expect(screen.queryByRole("button", { name: "Full screen" })).not.toBeInTheDocument();
  });
});

describe("Review page, paper by paper", () => {
  const VERIFY = "POST /projects/demo/answers/verify";
  const SAVE = "POST /projects/demo/answers";
  /** Shows a paper, then the row of the question whose text matches. */
  async function row(paper: string, question: RegExp) {
    const picker = screen.getByRole("combobox", { name: "Paper" });
    const id = within(picker).getByRole<HTMLOptionElement>("option", { name: new RegExp(paper) }).value;
    if ((picker as HTMLSelectElement).value !== id) await userEvent.selectOptions(picker, id);
    return (await screen.findByRole("button", { name: question })).closest("li") as HTMLElement;
  }

  it("opens on the first paper that needs the person, and every paper can be reached", async () => {
    server("awaiting_review", { ...ANSWERED, checks_due: ["p-two Q1"] });
    await open();
    const picker = screen.getByRole("combobox", { name: "Paper" });
    expect(within(picker).getAllByRole("option").map((o) => o.textContent)).toEqual(["● ⚠ Second paper", "⚠ LongBench paper"]);
    expect(picker).toHaveValue("p-two");
    expect(screen.getByRole("button", { name: "← Previous" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next →" }));
    expect(picker).toHaveValue("p-long");
    expect(screen.getByRole("region", { name: "Answers for LongBench paper" })).toBeInTheDocument();
  });

  it("goes to the next answer that needs the person, from the line of what blocks approval (#1013)", async () => {
    server("awaiting_review", { ...ANSWERED, checks_due: ["p-long Q2", "p-two Q1"] });
    await open();
    const list = within(screen.getByRole("region", { name: "Paper list" }));
    expect(list.getAllByRole("button").map((b) => b.textContent)).toHaveLength(2);
    const next = within(screen.getByRole("region", { name: "Before you approve" })).getByRole("button", { name: "Go to the next" });
    await userEvent.click(next);
    expect(screen.getByRole("region", { name: "Answers for LongBench paper" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Which task family/ })).toHaveFocus();
    await userEvent.click(next);
    expect(screen.getByRole("region", { name: "Answers for Second paper" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Which benchmark/ })).toHaveFocus();
    // an open edit holds the paper, and so the button
    await userEvent.click(within(await row("Second", /Which benchmark/)).getByRole("button", { name: "Edit" }));
    expect(next).toBeDisabled();
    expect(list.getByRole("button", { name: /LongBench/ })).toBeDisabled();
    expect(screen.getByText("Save or cancel your edit to change paper.")).toBeInTheDocument();
  });

  it("opens the next answer's evidence from the summary table (#1013)", async () => {
    server("awaiting_review", { ...ANSWERED, checks_due: ["p-two Q1"] });
    await open();
    await userEvent.click(screen.getByRole("button", { name: "Summary table" }));
    await userEvent.click(screen.getByRole("button", { name: "Go to the next" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent("Second paper");
  });

  it("shows the paper beside its answers with the chosen answer's quote found", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    await row("LongBench", /Which benchmark/);
    const paper = await screen.findByRole("region", { name: "The paper" });
    await waitFor(() => expect(paper.querySelector("mark")).toHaveTextContent("We introduce LongBench"));
    expect(within(paper).getByText(/Page 1/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Which task family/ }));
    await waitFor(() => expect(within(paper).getByText(/Page 2/)).toBeInTheDocument()); // cited p. 3, found on p. 2
    expect(paper.querySelector("mark")).toHaveTextContent("Tasks include QA");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows each suggestion with its quote, page, check and whose it is", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const suggested = within(await row("LongBench", /Which benchmark/));
    expect(suggested.getByText("LongBench")).toBeInTheDocument();
    expect(suggested.getByText(/We introduce LongBench/)).toHaveTextContent("p. 1");
    expect(suggested.getByText("Suggested by the agent")).toBeInTheDocument();
    const checked = within(await row("Second", /Which task family/));
    expect(checked.getByText("✓ Checked by dana")).toBeInTheDocument();
    expect(checked.queryByRole("button", { name: "Accept" })).toBeNull();
  });

  it("accepts a suggestion", async () => {
    const calls = server("awaiting_review", ANSWERED, { [VERIFY]: { recorded: {} } });
    await open();
    await userEvent.click(within(await row("LongBench", /Which benchmark/)).getByRole("button", { name: "Accept" }));
    await waitFor(() => {
      expect(calls.find((c) => c.path.endsWith("/answers/verify"))?.body).toEqual({ by: "dana", paper: "p-long", question: "Q1" });
    });
  });

  it("edits a suggestion from where it stands, with the question's own choices", async () => {
    const calls = server("awaiting_review", ANSWERED, { [SAVE]: { recorded: [] } });
    await open();
    const answer = await row("LongBench", /Which task family/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    const select = within(answer).getByRole("combobox", { name: "Answer" });
    expect(select).toHaveValue("QA");
    expect(within(answer).getByRole("textbox", { name: "Quote" })).toHaveValue("Tasks include QA");
    await userEvent.selectOptions(select, "Other");
    await userEvent.click(within(answer).getByRole("button", { name: "Save my answer" }));
    await waitFor(() => {
      expect(JSON.stringify(calls.find((c) => c.method === "POST" && c.path.endsWith("/answers"))?.body)).toContain('"answer":"Other"');
    });
    await waitFor(() => expect(within(answer).queryByRole("button", { name: "Save my answer" })).toBeNull());
  });

  it("takes text selected in the paper as the edit's quote and page", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const answer = await row("LongBench", /Which benchmark/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    const paper = await screen.findByRole("region", { name: "The paper" });
    const text = (await within(paper).findByText(/We introduce/)) as HTMLElement;
    const selection = window.getSelection();
    selection?.removeAllRanges();
    const range = document.createRange();
    range.selectNodeContents(text);
    selection?.addRange(range);
    fireEvent.click(within(paper).getByRole("button", { name: "Use selected text as the quote" }));
    const quote = within(answer).getByRole<HTMLTextAreaElement>("textbox", { name: "Quote" });
    expect(quote.value).toContain("We introduce");
    expect(within(answer).getByRole("spinbutton", { name: "Page" })).toHaveValue(1);
    expect(within(answer).getByRole("textbox", { name: "Answer" })).toHaveValue("LongBench");
  });

  it("will not save an edit without a quote, and holds the paper while an edit is open", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const answer = await row("LongBench", /Which benchmark/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    await userEvent.clear(within(answer).getByRole("textbox", { name: "Quote" }));
    expect(within(answer).getByRole("button", { name: "Save my answer" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Paper" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next →" })).toBeDisabled();
    await userEvent.click(within(answer).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("combobox", { name: "Paper" })).toBeEnabled();
  });

  it("holds the paper and the view while a note is typed and not saved (#316)", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    await row("LongBench", /Which benchmark/);
    const note = await screen.findByLabelText("Note on this paper");
    await userEvent.type(note, " again");
    expect(screen.getByRole("combobox", { name: "Paper" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next →" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Summary table" })).toBeDisabled();
    expect(screen.getByText("Save your note, or undo your changes to it, to change paper.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Undo changes" }));
    expect(note).toHaveValue("Check table 3");
    expect(screen.getByRole("combobox", { name: "Paper" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Summary table" })).toBeEnabled();
  });

  it("holds the approval while an answer is being written, and says why (#316)", async () => {
    // review of #754, R2-1: the approval would close the edit unsaved, and it could not be saved after
    const calls = server("awaiting_review", ANSWERED);
    await open();
    const approve = screen.getByRole("button", { name: /^Approve/ });
    expect(approve).toBeEnabled();
    const answer = await row("LongBench", /Which task family/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    expect(approve).toBeDisabled();
    expect(screen.getByText(/Save or cancel the answer or note you are writing before approving/)).toBeInTheDocument();
    await userEvent.click(approve);
    expect(calls.some((c) => c.path.endsWith("/approve"))).toBe(false);
    await userEvent.click(within(answer).getByRole("button", { name: "Cancel" }));
    expect(approve).toBeEnabled();
    expect(screen.queryByText(/before approving/)).not.toBeInTheDocument();
  });

  it("keeps an open edit when the person looks at another stage and comes back (#316)", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const answer = await row("LongBench", /Which task family/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    await userEvent.selectOptions(within(answer).getByRole("combobox", { name: "Answer" }), "Other");
    const rail = screen.getByRole("navigation", { name: "Review stages" });
    await userEvent.click(within(rail).getByRole("button", { name: "Gather" }));
    await waitFor(() => expect(screen.queryByRole("combobox", { name: "Answer" })).not.toBeInTheDocument());
    await userEvent.click(within(rail).getByRole("button", { name: "Review" }));
    expect(await screen.findByRole("combobox", { name: "Answer" })).toHaveValue("Other");
    expect(screen.getByRole("textbox", { name: "Quote" })).toHaveValue("Tasks include QA");
  });

  it("shows a failed save beside the answer and keeps the edit", async () => {
    server("awaiting_review", ANSWERED); // no route for the save: the server refuses it
    await open();
    const answer = await row("LongBench", /Which benchmark/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    const field = within(answer).getByRole("textbox", { name: "Answer" });
    await userEvent.clear(field);
    await userEvent.type(field, "My answer");
    await userEvent.click(within(answer).getByRole("button", { name: "Save my answer" }));
    expect(await within(answer).findByRole("alert")).toHaveTextContent("unexpected POST");
    expect(within(answer).getByRole("textbox", { name: "Answer" })).toHaveValue("My answer");
  });

  it("marks an answer not reported", async () => {
    const calls = server("awaiting_review", ANSWERED, { [SAVE]: { recorded: [] } });
    await open();
    await userEvent.click(within(await row("LongBench", /Which benchmark/)).getByRole("button", { name: "Not reported" }));
    await waitFor(() => {
      expect(JSON.stringify(calls.find((c) => c.method === "POST" && c.path.endsWith("/answers"))?.body)).toContain('"found":false');
    });
  });

  it("hides a calibration suggestion, also from the edit form and the paper, until asked", async () => {
    server("awaiting_review", { ...ANSWERED, calibration: { ...ANSWERED.calibration, unchecked: ["p-long"] } });
    await open();
    await row("LongBench", /Which benchmark/);
    await userEvent.click(screen.getByRole("button", { name: /Which task family/ })); // cited on page 3
    const paperFirst = await screen.findByRole("region", { name: "The paper" });
    await within(paperFirst).findByText(/We introduce/);
    expect(within(paperFirst).getByText(/Page 1/)).toBeInTheDocument(); // the hidden answer's page does not show
    await userEvent.click(screen.getByRole("button", { name: /Which benchmark/ }));
    const answer = await row("LongBench", /Which benchmark/);
    // its hidden answer failed a quote check, which must not show either
    expect(within(screen.getByRole("combobox", { name: "Paper" })).getAllByRole("option")[0].textContent).toBe("● LongBench paper");
    expect(within(answer).queryByText("LongBench")).toBeNull();
    expect(within(answer).queryByRole("button", { name: "Accept" })).toBeNull();
    const paper = await screen.findByRole("region", { name: "The paper" });
    await within(paper).findByText(/We introduce/);
    expect(paper.querySelector("mark")).toBeNull();
    await userEvent.click(within(answer).getByRole("button", { name: "Answer it yourself" }));
    expect(within(answer).getByRole("textbox", { name: "Answer" })).toHaveValue("");
    expect(within(answer).getByRole("textbox", { name: "Quote" })).toHaveValue("");
    await userEvent.click(within(answer).getByRole("button", { name: "Cancel" }));
    await userEvent.click(within(answer).getByRole("button", { name: "Show the agent's answer" }));
    expect(within(answer).getByText("LongBench")).toBeInTheDocument();
  });

  it("lets a read-only member change nothing, and offers no edits once approved", async () => {
    server("awaiting_review", ANSWERED, {}, "read-only");
    const { unmount } = render(<StageView slug="demo" person="rita" />);
    await screen.findByRole("region", { name: "Answers" });
    const readOnly = within(await row("LongBench", /Which benchmark/));
    expect(readOnly.getByRole("button", { name: "Accept" })).toBeDisabled();
    expect(readOnly.getByRole("button", { name: "Edit" })).toBeDisabled();
    expect(readOnly.getByRole("button", { name: "Not reported" })).toBeDisabled();
    expect(await screen.findByRole("button", { name: "Use selected text as the quote" })).toBeDisabled();
    unmount();
    server("approved", ANSWERED);
    await open();
    expect(within(await row("LongBench", /Which benchmark/)).queryByRole("button", { name: "Edit" })).toBeNull();
  });

  it("stays on the paper when a save means it no longer needs the person", async () => {
    const draft = { ...ANSWERED, checks_due: ["p-two Q1"] };
    const calls = server("awaiting_review", draft, { [VERIFY]: { recorded: {} } });
    await open();
    const picker = screen.getByRole("combobox", { name: "Paper" });
    expect(picker).toHaveValue("p-two");
    draft.checks_due = []; // what the next load says
    await userEvent.click(within(await row("Second", /Which benchmark/)).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/checkpoints/review")).length).toBeGreaterThan(1));
    await waitFor(() => expect(within(picker).getAllByRole("option")[1].textContent).not.toContain("●"));
    expect(picker).toHaveValue("p-two");
  });

  it("keeps a page turned by hand when another answer has not been chosen", async () => {
    const draft: Omit<typeof ANSWERED, "answers"> & { answers: Record<string, unknown>[] } = { ...ANSWERED };
    server("awaiting_review", draft, { [VERIFY]: { recorded: {} } });
    await open();
    const answer = await row("LongBench", /Which benchmark/);
    const paper = await screen.findByRole("region", { name: "The paper" });
    await within(paper).findByText(/We introduce/);
    await userEvent.click(within(paper).getByRole("button", { name: "Next page" }));
    expect(within(paper).getByText(/Page 2/)).toBeInTheDocument();
    // the next load brings new objects with the same quote and page, now checked by a person
    draft.answers = draft.answers.map((a) =>
      a.paper_id === "p-long" && a.question_id === "Q1" ? { ...a, source: "person", verified_by: "dana" } : { ...a },
    );
    await userEvent.click(within(answer).getByRole("button", { name: "Accept" }));
    await within(answer).findByText("✓ Checked by dana");
    expect(within(paper).getByText(/Page 2/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Which task family/ }));
    await waitFor(() => expect(paper.querySelector("mark")).toHaveTextContent("Tasks include QA"));
  });

  it("has no filter chips, and an open edit holds the view too", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    expect(screen.queryByRole("button", { name: /Needs you/ })).toBeNull();
    const answer = await row("LongBench", /Which benchmark/);
    await userEvent.click(within(answer).getByRole("button", { name: "Edit" }));
    expect(screen.getByRole("button", { name: "Summary table" })).toBeDisabled();
    await userEvent.click(within(answer).getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Summary table" })).toBeEnabled();
  });

  it("marks and explains a failed quote check", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    const options = within(screen.getByRole("combobox", { name: "Paper" })).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["● ⚠ LongBench paper", "● ⚠ Second paper"]);
    const failed = await row("LongBench", /Which task family/);
    expect(within(failed).getByText(/page/i, { selector: "p.hint" })).toBeInTheDocument();
  });

  it("offers selected text to the chosen answer, and ignores it with no question", async () => {
    const select = (node: HTMLElement) => {
      const selection = window.getSelection();
      selection?.removeAllRanges();
      const range = document.createRange();
      range.selectNodeContents(node);
      selection?.addRange(range);
    };
    server("awaiting_review", ANSWERED);
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    await screen.findByRole("region", { name: "Answers" });
    const answer = await row("LongBench", /Which benchmark/);
    let paper = await screen.findByRole("region", { name: "The paper" });
    select(await within(paper).findByText(/We introduce/));
    fireEvent.click(within(paper).getByRole("button", { name: "Use selected text as the quote" }));
    expect(within(answer).getByRole<HTMLTextAreaElement>("textbox", { name: "Quote" }).value).toContain("We introduce");
    unmount();
    server("awaiting_review", { ...ANSWERED, questions: [], answers: [], checks_due: [] });
    render(<StageView slug="demo" person="dana" />);
    paper = await screen.findByRole("region", { name: "The paper" });
    select(await within(paper).findByText(/We introduce/));
    fireEvent.click(within(paper).getByRole("button", { name: "Use selected text as the quote" }));
    expect(screen.queryByRole("textbox", { name: "Quote" })).toBeNull();
    expect(screen.getByRole("combobox", { name: "Paper" })).toBeEnabled();
  });

  it("remembers a move to the summary table", async () => {
    server("awaiting_review", ANSWERED);
    await open();
    await userEvent.click(screen.getByRole("button", { name: "Summary table" }));
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(localStorage.getItem("literate.review.layout")).toBe("table");
  });
  it("keeps Tab inside the panel and gives focus back to the cell that opened it, also after a step (#762)", async () => {
    showTable(); // the cells are buttons named for their question and paper there
    server("awaiting_review", ANSWERED);
    await open();
    // clicking the cell focuses it before the panel opens, as a keyboard user's Enter would
    await userEvent.click(await screen.findByRole("button", { name: /^Q1 for LongBench paper/ }));
    let panel = await screen.findByRole("dialog");
    // Tab, then Shift+Tab, further than the panel has controls: focus never reaches the page behind
    for (const shift of [false, true]) {
      for (let press = 0; press < 25; press += 1) {
        await userEvent.tab({ shift });
        expect(panel).toContainElement(document.activeElement as HTMLElement);
      }
    }
    // focus fallen out (plain text clicked): the next Tab comes back into the panel
    (document.activeElement as HTMLElement).blur();
    await userEvent.tab();
    expect(panel).toContainElement(document.activeElement as HTMLElement);
    // Next draws the panel anew; closing it still gives focus back to the first opener
    await userEvent.click(within(panel).getByRole("button", { name: "Next →" }));
    panel = await screen.findByRole("dialog");
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /^Q1 for LongBench paper/ })).toHaveFocus();
  });

  it("moves Tab on past a closed note in a paper with none (#762)", async () => {
    showTable();
    server("awaiting_review", ANSWERED);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^Q1 for Second paper/ }));
    const panel = await screen.findByRole("dialog");
    const summary = await within(panel).findByText(/Your note on this paper/);
    expect(summary.closest("details")).not.toHaveAttribute("open");
    // the trap counts the summary as a stop and not the note hidden in the closed details, so it
    // leaves a Tab on the summary to the browser, which moves past it (jsdom shows hidden fields,
    // so the browser's own move cannot be shown here: this checks what the trap goes by)
    const stops = tabStops(panel);
    expect(stops).toContain(summary);
    expect(stops).not.toContain(within(panel).getByLabelText("Note on this paper"));
  });

  it("gives focus back to the first opener after a step taken with focus on the page (#762)", async () => {
    showTable();
    server("awaiting_review", ANSWERED);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^Q1 for LongBench paper/ }));
    await screen.findByRole("dialog");
    (document.activeElement as HTMLElement).blur(); // plain text clicked: focus on the page
    await userEvent.keyboard("j"); // step to the next answer that needs the person
    await screen.findByRole("dialog");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /^Q1 for LongBench paper/ })).toHaveFocus();
  });

  it("keeps Tab inside the panel with the PDF shown, and the text is a stop (#762)", async () => {
    showTable();
    server("awaiting_review", ANSWERED);
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^Q1 for LongBench paper/ }));
    const panel = await screen.findByRole("dialog");
    expect(await within(panel).findByRole("region", { name: /^Text of / })).toHaveAttribute("tabindex", "0");
    await userEvent.click(within(panel).getByRole("tab", { name: "PDF" }));
    for (let press = 0; press < 25; press += 1) {
      await userEvent.tab();
      expect(panel).toContainElement(document.activeElement as HTMLElement);
    }
  });

  it("gives focus back to the first opener after Verify moved on to the next answer (#762)", async () => {
    showTable();
    server("awaiting_review", ANSWERED, { "POST /projects/demo/answers/verify": { recorded: {} } });
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^Q2 for LongBench paper/ }));
    const first = await screen.findByRole("dialog");
    await userEvent.click(within(first).getByRole("button", { name: /^Verify/ })); // records, then moves on
    await waitFor(() => expect(screen.getByRole("dialog")).not.toBe(first));
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /^Q2 for LongBench paper/ })).toHaveFocus();
  });

  it("gives focus to the cell shown last when the opener's row has left the table (#878)", async () => {
    showTable();
    // verifying p-long's only open answer takes its row out of the "needs you" table
    const draft = structuredClone(ANSWERED);
    server("awaiting_review", draft, { "POST /projects/demo/answers/verify": { recorded: {} } });
    await open();
    await userEvent.click(await screen.findByRole("button", { name: /^Q2 for LongBench paper/ }));
    const first = await screen.findByRole("dialog");
    draft.checks_due = ["p-two Q1"];
    draft.answers[1] = { ...draft.answers[1], verified_by: "dana" as unknown as null }; // the fixture types it as null
    await userEvent.click(within(first).getByRole("button", { name: /^Verify/ })); // records, moves on to p-two Q1
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Q2 for LongBench paper/ })).not.toBeInTheDocument());
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(document.body).not.toHaveFocus();
    expect(document.activeElement?.getAttribute("aria-label") ?? "").toMatch(/^Q1 for Second paper(, needs your check)?$/); // p-two's
  });

  it("gives focus to the chosen filter chip when the table it filters is left empty (#878)", async () => {
    showTable();
    const draft = structuredClone(ANSWERED);
    draft.checks_due = ["p-long Q2"]; // one answer needs the person
    server("awaiting_review", draft, { "POST /projects/demo/answers/verify": { recorded: {} } });
    const grid = await open();
    const needs = within(grid).getByRole("button", { name: /^Needs you/ });
    await userEvent.click(needs);
    await userEvent.click(await screen.findByRole("button", { name: /^Q2 for LongBench paper/ }));
    const panel = await screen.findByRole("dialog");
    draft.checks_due = [];
    draft.answers[1] = { ...draft.answers[1], verified_by: "dana" as unknown as null };
    await userEvent.click(within(panel).getByRole("button", { name: /^Verify/ }));
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Q2 for LongBench paper/ })).not.toBeInTheDocument());
    if (screen.queryByRole("dialog")) await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(within(grid).getByRole("button", { name: /^Needs you/ })).toHaveFocus();
  });
});

describe("the chat beside the workspace (H5-12)", () => {
  const ABOUT = "About the paper on screen:";
  const REPLY = { ok: true, reply: "It does.", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 };

  /** The whole app on the Review stage, with the chat (which starts hidden there) opened. */
  async function openApp(draft: unknown = ANSWERED) {
    window.history.replaceState(null, "", "/reviews/demo/review");
    const calls = server("awaiting_review", draft, {
      "GET /projects": { projects: ["demo"] },
      "GET /projects/demo/chat": { messages: [] },
      "POST /projects/demo/chat/stream": { done: REPLY },
      "POST /projects/demo/answers/verify": { verified: 1 },
    });
    render(<App session={{ account: { username: "dana", admin: false }, logOut: () => {} }} />);
    await screen.findByRole("combobox", { name: "Paper" });
    await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
    return calls;
  }

  const chat = () => screen.getByRole("complementary", { name: "Project chat" });
  const ask = (text: string) => userEvent.type(within(chat()).getByRole("textbox", { name: "Message" }), `${text}{Enter}`);
  const sent = (calls: Call[]) => calls.filter((c) => c.method === "POST" && c.path === "/projects/demo/chat/stream").map((c) => c.body);

  afterEach(() => window.history.replaceState(null, "", "/"));

  it("says which paper is on screen and sends it, and follows the person to another paper", async () => {
    const calls = await openApp();
    expect(within(chat()).getByText(ABOUT).parentElement).toHaveTextContent("LongBench paper");
    await ask("what is it?");
    await waitFor(() => expect(sent(calls)).toEqual([{ text: "what is it?", paper: "p-long" }]));
    await userEvent.click(screen.getByRole("button", { name: "Next →" }));
    expect(within(chat()).getByText(ABOUT).parentElement).toHaveTextContent("Second paper");
    await ask("and this?");
    await waitFor(() => expect(sent(calls)[1]).toEqual({ text: "and this?", paper: "p-two" }));
  });

  it("does not send a calibration paper nobody has answered yet, and says why, until it is answered (#931)", async () => {
    const draft: Record<string, unknown> = { ...ANSWERED, chat_withheld: ["p-long"] };
    const calls = await openApp(draft);
    const SILENT = "I can talk about this paper once you've answered it.";
    expect(within(chat()).getByText(SILENT)).toBeInTheDocument();
    expect(within(chat()).queryByText(ABOUT)).toBeNull();
    await ask("what next?");
    await waitFor(() => expect(sent(calls)).toEqual([{ text: "what next?" }]));
    draft.chat_withheld = []; // answered: the server no longer lists it
    await userEvent.click(screen.getAllByRole("button", { name: "Accept" })[0]);
    expect(await within(chat()).findByText(ABOUT)).toBeInTheDocument();
    expect(within(chat()).queryByText(SILENT)).toBeNull();
    await ask("and it?");
    await waitFor(() => expect(sent(calls)[1]).toEqual({ text: "and it?", paper: "p-long" }));
  });

  it("sends no paper from the summary table, which shows none", async () => {
    const calls = await openApp();
    await userEvent.click(screen.getByRole("button", { name: "Summary table" }));
    expect(within(chat()).queryByText(ABOUT)).toBeNull();
    await ask("how many?");
    await waitFor(() => expect(sent(calls)).toEqual([{ text: "how many?" }]));
  });

  it("stops on leaving Review, also while the page is kept for a note not saved (#316)", async () => {
    const calls = await openApp();
    await userEvent.type(await screen.findByRole("textbox", { name: "Note on this paper" }), "x");
    const stages = screen.getByRole("navigation", { name: "Review stages" });
    await userEvent.click(within(stages).getByRole("button", { name: /Filter/ }));
    await waitFor(() => expect(within(chat()).queryByText(ABOUT)).toBeNull());
    await ask("where are we?");
    await waitFor(() => expect(sent(calls)).toEqual([{ text: "where are we?" }]));
    await userEvent.click(within(stages).getByRole("button", { name: /^Review/ }));
    expect(await within(chat()).findByText(ABOUT)).toBeInTheDocument(); // and is told again on return
  });
});
