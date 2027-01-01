import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CHECK_WORDS } from "../../reviewView";
import { afterEach, describe, expect, it, vi } from "vitest";
import AppraisalPage from "./AppraisalPage";
import StageView from "../../StageView";
import type { ProjectStatus } from "../../api";
import { OWN_MODEL_NEEDED } from "../../access";
import { withoutModelConnection } from "../../runHeld.testing";

const CHECKPOINTS = ["project", "scoping", "gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis"];

function status(state: ProjectStatus["status"], checkpoint = "appraisal"): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "systematic",
    settings_bundle: "systematic",
    protocol_version: 1,
    checkpoint,
    checkpoints: CHECKPOINTS,
    status: state,
    done: false,
    papers: 3,
    decisions: 3,
    answers: 0,
    spent_usd: 0,
    send_back_notes: [],
  };
}

const TOOL = {
  id: "se-quality-2008",
  version: "2008",
  name: "Quality criteria (Dybå & Dingsøyr 2008)",
  source: "Dybå and Dingsøyr 2008",
  answers: [
    { id: "yes", label: "Yes", needs_quote: true },
    { id: "no", label: "No", needs_quote: false },
  ],
  screening: { items: [{ id: "1", text: "Is the paper based on research?" }] },
  criteria: [
    { id: "4", text: "Was the research design appropriate?" },
    { id: "5", text: "Was the recruitment strategy appropriate?" },
  ],
  categories: [],
};

const judgement = (study_id: string, item_id: string, changes: Record<string, unknown> = {}) => ({
  id: `run1:${study_id}:${item_id}`,
  study_id,
  paper_id: study_id,
  category: null,
  item_id,
  judgement: "yes",
  reason: "The paper says so.",
  quote: "We ran a controlled experiment",
  page: 1,
  quote_check: "exact",
  by: "appraisal-agent",
  confirms: null,
  ...changes,
});

const study = (id: string, judgements: unknown[], changes: Record<string, unknown> = {}) => ({
  study_id: id,
  report_ids: [id],
  primary_report: id,
  design: "experiment",
  design_reason: `${id} assigns teams to two conditions.`,
  judgements,
  confirmed: 0,
  ...changes,
});

const VIEW = {
  tool: TOOL,
  studies: [
    // all confirmed: comes last
    study("p-done", [judgement("p-done", "1", { by: "dana", confirms: "x" }), judgement("p-done", "4", { by: "dana", confirms: "y" })]),
    // an unquoted judgement: second
    study("p-two", [judgement("p-two", "5", { judgement: "no", quote: null, page: null, quote_check: null }), judgement("p-two", "1")], {
      design: "case study",
      design_reason: "One company is observed over a year.",
    }),
    // a quote that was not found: first
    study("p-long", [
      judgement("p-long", "4", { quote: "a claim of 99% accuracy", quote_check: "not_found" }),
      judgement("p-long", "1"),
      judgement("p-long", "5", { judgement: "no", quote: null, page: null, quote_check: null }),
    ]),
  ],
};

const LIBRARY = [
  { id: "p-long", title: "Long study", has_pdf: true, has_text: true },
  { id: "p-two", title: "Second study", has_pdf: true, has_text: true },
  { id: "p-done", title: "Done study", has_pdf: true, has_text: true },
];

const PAGES = [
  { page: 1, text: "Method. We ran a controlled experiment with twelve teams." },
  { page: 2, text: "Results follow." },
];

type Call = { method: string; path: string; body: unknown };
type Route = unknown | { status: number; body: unknown };

function server(state: ProjectStatus["status"], routes: Record<string, Route> = {}, view: unknown = VIEW, checkpoint = "appraisal") {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      const key = `${method} ${path}`;
      if (key in routes) {
        const route = routes[key] as { status?: number; body?: unknown };
        return route && typeof route === "object" && "status" in route ? json(route.body, route.status) : json(routes[key]);
      }
      if (method === "GET" && path === "/projects/demo") return json(status(state, checkpoint));
      if (method === "GET" && path.startsWith("/projects/demo/checkpoints/")) return json({ checkpoint, status: state });
      if (method === "GET" && path === "/projects/demo/appraisal") return json(view);
      if (method === "GET" && path === "/projects/demo/papers") return json({ papers: LIBRARY });
      if (/^\/projects\/demo\/papers\/[^/]+\/pages$/.test(path)) return json({ pages: PAGES });
      if (path === "/config") return json({ runtimes: [], connectors: [], problems: [] });
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (path === "/config/llm/check") return json({ runtime: null, active: true, reason: null, model: null, model_listed: null, models: [], base_url: null, ms: 1 });
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

async function open(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  return screen.findByRole("region", { name: "Judgements by study" });
}

async function openCell(name: RegExp) {
  await userEvent.click(screen.getByRole("button", { name }));
  return screen.findByRole("dialog");
}

const posted = (calls: Call[], path: string) => calls.filter((c) => c.method === "POST" && c.path === path).map((c) => c.body);

describe("Appraisal page", () => {
  it("is in the stage rail only for a review type whose checkpoints include appraisal", async () => {
    server("awaiting_review");
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("button", { name: "Appraisal" })).toBeInTheDocument();
    unmount();
    vi.unstubAllGlobals();
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        calls.push(url);
        const scoping = { ...status("not_started", "review"), review_type: "scoping", checkpoints: ["project", "scoping", "gather.upload", "filter", "review", "synthesis"] };
        return new Response(JSON.stringify(url === "/api/projects/demo" ? scoping : { detail: "x" }), { status: url === "/api/projects/demo" ? 200 : 404 });
      }),
    );
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("button", { name: "Review" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Appraisal" })).not.toBeInTheDocument();
  });

  it("shows a study × criterion grid with each study's design and reason, failed quotes and not reported first", async () => {
    server("awaiting_review");
    const grid = await open();
    expect(within(grid).getAllByRole("columnheader").map((h) => h.querySelector(".crit-id")?.textContent ?? h.textContent)).toEqual([
      "Study",
      "1",
      "4",
      "5",
    ]);
    expect(within(grid).getAllByRole("rowheader").map((h) => h.querySelector(".queue-title")?.textContent)).toEqual([
      "Long study",
      "Second study",
      "Done study",
    ]);
    const second = within(grid).getAllByRole("rowheader")[1];
    expect(second).toHaveTextContent("case study");
    expect(second).toHaveTextContent("One company is observed over a year.");
    expect(within(grid).getByRole("button", { name: "4 for Long study, needs your check" })).toHaveAccessibleDescription("Yes · quote: not found · the agent's, not confirmed");
    expect(within(grid).getByRole("button", { name: "5 for Second study, needs your check" })).toHaveTextContent("Non/r");
    expect(within(grid).getByRole("button", { name: "1 for Done study" })).toHaveAccessibleDescription("Yes · quote: exact · by dana");
    expect(second).toHaveTextContent("2 to confirm");
    expect(within(grid).getAllByRole("rowheader")[2]).toHaveTextContent("confirmed by dana");
    // what the marks mean and what a column asks can be read without hovering
    expect(grid).toHaveTextContent("Outlined: needs you. ! the quote was not found, or is on another page. n/r not reported in the paper. ? the agent could not judge.");
    expect(within(grid).getByText("What each criterion asks").closest("details")).toHaveTextContent("5Was the recruitment strategy appropriate?");
    // a criterion the study was not judged on (another category) is an empty cell, not a button
    expect(within(grid).queryByRole("button", { name: /^5 for Done study/ })).not.toBeInTheDocument();
    // said in the decision bar, beside Approve, not over the work (#964)
    const decision = screen.getByRole("group", { name: "Your decision" });
    expect(within(decision).getByRole("region", { name: "Before you approve" })).toHaveTextContent("5 judgements not confirmed or overridden by you");
  });

  it("keeps the grid on screen when a reload fails, says why, and clears it on the next one", async () => {
    // the page loads with useLoad: a failed reload keeps what is shown
    server("awaiting_review");
    const show = (revision: number) => (
      <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
    );
    const { rerender } = render(show(0));
    await screen.findByRole("region", { name: "Judgements by study" });
    const good = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) =>
      String(url).endsWith("/projects/demo/appraisal")
        ? new Response(JSON.stringify({ detail: "the database is away" }), { status: 503 })
        : good(url, init),
    ));
    rerender(show(1));
    expect(await screen.findByRole("alert")).toHaveTextContent("the database is away");
    expect(screen.getByRole("region", { name: "Judgements by study" })).toBeInTheDocument();
    vi.stubGlobal("fetch", good);
    rerender(show(2));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getByRole("region", { name: "Judgements by study" })).toBeInTheDocument();
  });

  it("opens a cell at the cited page with the quote highlighted", async () => {
    server("awaiting_review");
    await open();
    const panel = await openCell(/^1 for Long study/);
    expect(await within(panel).findByText("The quote is highlighted below.")).toBeInTheDocument();
    expect(panel.querySelector("mark")?.textContent).toBe("We ran a controlled experiment");
    expect(within(panel).getByText("The paper says so.")).toBeInTheDocument();
    expect(within(panel).getByText(/Design:/)).toHaveTextContent("experiment");
  });

  it("says a not-reported judgement has no quote", async () => {
    server("awaiting_review");
    await open();
    const panel = await openCell(/^5 for Second study/);
    expect(within(panel).getByText(/No quote: the agent found this not reported/)).toBeInTheDocument();
    expect(panel.querySelector("mark")).toBeNull();
  });

  it("confirms a judgement with the person's name and moves on to the next that needs them", async () => {
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/confirm": { recorded: {} } });
    await open();
    const panel = await openCell(/^4 for Long study/);
    await userEvent.click(within(panel).getByRole("button", { name: /Confirm/ }));
    await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/confirm")).toEqual([{ by: "dana", study: "p-long", item: "4" }]));
    expect(await screen.findByRole("dialog", { name: "1 for Long study" })).toBeInTheDocument();
  });

  it("shows the API's refusal of a confirmation", async () => {
    server("awaiting_review", {
      "POST /projects/demo/appraisal/confirm": { status: 422, body: { detail: "p-long 4 is already a person's judgement" } },
    });
    await open();
    const panel = await openCell(/^4 for Long study/);
    await userEvent.click(within(panel).getByRole("button", { name: /Confirm/ }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("p-long 4 is already a person's judgement");
  });

  it("overrides with a reason, and a quote and page when the answer needs one", async () => {
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } });
    await open();
    const panel = await openCell(/^5 for Second study/);
    await userEvent.click(within(panel).getByRole("button", { name: "Override" }));
    const form = within(panel).getByRole("form", { name: "Your judgement" });
    const save = within(form).getByRole("button", { name: "Save my judgement" });
    await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "yes");
    expect(save).toBeDisabled(); // no reason yet
    await userEvent.type(within(form).getByLabelText("Reason (required)"), "Section 3 describes the sampling.");
    expect(save).toBeDisabled(); // "Yes" needs a quote
    await userEvent.type(within(form).getByLabelText("Quote"), "We ran a controlled experiment");
    await userEvent.clear(within(form).getByLabelText("Page"));
    await userEvent.type(within(form).getByLabelText("Page"), "1");
    await userEvent.click(save);
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        {
          by: "dana",
          study: "p-two",
          item: "5",
          judgement: "yes",
          reason: "Section 3 describes the sampling.",
          quote: "We ran a controlled experiment",
          paper: "p-two",
          page: 1,
        },
      ]),
    );
  });

  it("overrides to an answer that needs no quote with only a reason, and shows the API's refusal", async () => {
    const calls = server("awaiting_review", {
      "POST /projects/demo/appraisal/override": { status: 422, body: { detail: "judgements are recorded at 'appraisal'" } },
    });
    await open();
    const panel = await openCell(/^4 for Long study/);
    await userEvent.click(within(panel).getByRole("button", { name: "Override" }));
    const form = within(panel).getByRole("form", { name: "Your judgement" });
    await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "no");
    expect(within(form).queryByLabelText("Quote")).not.toBeInTheDocument();
    await userEvent.type(within(form).getByLabelText("Reason (required)"), "The claim is not in the paper.");
    await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("judgements are recorded at 'appraisal'");
    expect(posted(calls, "/projects/demo/appraisal/override")[0]).toMatchObject({ judgement: "no", quote: null, paper: null, page: null });
    expect(within(panel).getByRole("form", { name: "Your judgement" })).toBeInTheDocument(); // the person's work stays
  });

  it("confirms all of a study's judgements and says which ones are left for the person", async () => {
    const calls = server("awaiting_review", {
      "POST /projects/demo/appraisal/confirm-study": { recorded: [{}, {}], skipped: ["4"] },
    });
    const grid = await open();
    const row = within(grid).getAllByRole("rowheader")[0];
    await userEvent.click(within(row).getByRole("button", { name: "Confirm all for this study" }));
    await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/confirm-study")).toEqual([{ by: "dana", study: "p-long" }]));
    expect(await screen.findByText(/Confirmed 2 judgements of Long study. Open the other yourself: the quote was not found \(4\)/)).toBeInTheDocument();
    // a study with nothing left to confirm offers no such button
    expect(within(within(grid).getAllByRole("rowheader")[2]).queryByRole("button", { name: "Confirm all for this study" })).not.toBeInTheDocument();
  });

  it("runs the appraisal agent and reports a run that stopped", async () => {
    const calls = server("not_started", {
      "POST /projects/demo/appraisal/run": { job_id: "job-1" },
      "GET /projects/demo/jobs/job-1": { job_id: "job-1", state: "done", result: { ok: false, stop_reason: "budget", reason: "the budget is spent" } },
    }, { tool: TOOL, studies: [study("p-long", [])] });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run the appraisal agent" }));
    expect(await screen.findByText(/The agent is appraising each study/)).toBeInTheDocument();
    expect(await screen.findByText("The run stopped: the budget is spent", {}, { timeout: 3000 })).toBeInTheDocument();
    expect(posted(calls, "/projects/demo/appraisal/run")).toEqual([{}]);
  });

  it("holds the appraisal agent, with the reason, when the review has no model connection to run on (#995)", async () => {
    const calls = server("not_started", {}, { tool: TOOL, studies: [study("p-long", [])] });
    withoutModelConnection();
    render(<StageView slug="demo" person="dana" />);
    const run = await screen.findByRole("button", { name: "Run the appraisal agent" });
    await waitFor(() => expect(run).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(run).toBeDisabled();
    expect(posted(calls, "/projects/demo/appraisal/run")).toEqual([]);
  });

  it("approves and sends back the appraisal from the decision dock, showing the approval check's refusal", async () => {
    const calls = server("awaiting_review", {
      "POST /projects/demo/checkpoints/appraisal/approve": { status: 409, body: { detail: "5 judgements are not confirmed or overridden by a person" } },
      "POST /projects/demo/checkpoints/appraisal/send-back": { status: "sent_back" },
    });
    await open();
    await userEvent.click(screen.getByRole("button", { name: "Approve the appraisal" }));
    expect(await screen.findByText("5 judgements are not confirmed or overridden by a person")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Note for the agent"), "Use the full text of p-long");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/checkpoints/appraisal/send-back")).toEqual([{ by: "dana", note: "Use the full text of p-long" }]),
    );
  });

  it("steps with j and k, confirms with c and closes with Escape", async () => {
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/confirm": { recorded: {} } });
    await open();
    await openCell(/^4 for Long study/);
    await userEvent.keyboard("j");
    expect(await screen.findByRole("dialog", { name: "1 for Long study" })).toBeInTheDocument();
    await userEvent.keyboard("k");
    expect(await screen.findByRole("dialog", { name: "4 for Long study" })).toBeInTheDocument();
    await userEvent.keyboard("c");
    await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/confirm")).toEqual([{ by: "dana", study: "p-long", item: "4" }]));
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("lets a read-only member record nothing", async () => {
    server("awaiting_review");
    asReadOnlyMember();
    const grid = await open("rita");
    expect(within(within(grid).getAllByRole("rowheader")[0]).getByRole("button", { name: "Confirm all for this study" })).toBeDisabled();
    const panel = await openCell(/^4 for Long study/);
    expect(within(panel).getByRole("button", { name: /Confirm/ })).toBeDisabled();
    expect(within(panel).getByRole("button", { name: "Override" })).toBeDisabled();
    expect(within(panel).getByText(/read-only, so you cannot confirm judgements/)).toBeInTheDocument();
  });

  it("takes a quote from another report of a linked study", async () => {
    const linked = {
      tool: TOOL,
      studies: [study("p-long", [judgement("p-long", "5", { judgement: "no", quote: null, page: null, quote_check: null })], { report_ids: ["p-long", "p-two"] })],
    };
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, linked);
    const grid = await open();
    expect(within(grid).getByRole("rowheader")).toHaveTextContent("2 reports");
    const panel = await openCell(/^5 for Long study/);
    await userEvent.click(within(panel).getByRole("button", { name: "Override" }));
    await userEvent.selectOptions(within(panel).getByLabelText("Judgement"), "yes");
    await userEvent.selectOptions(within(panel).getByLabelText("Report"), "p-two");
    await userEvent.type(within(panel).getByLabelText("Reason (required)"), "The journal version reports it.");
    await userEvent.type(within(panel).getByLabelText("Quote"), "We ran a controlled experiment");
    await userEvent.click(within(panel).getByRole("button", { name: "Save my judgement" }));
    await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/override")[0]).toMatchObject({ paper: "p-two", page: 1 }));
  });

  it("wraps with k as with j, shows a refused keyboard confirm in the dialog, and never confirms over an open override", async () => {
    const calls = server("awaiting_review", {
      "POST /projects/demo/appraisal/confirm": { status: 422, body: { detail: "the project is at 'synthesis'" } },
    });
    await open();
    await openCell(/^4 for Long study/); // the first judgement that needs the person
    await userEvent.keyboard("k");
    expect(await screen.findByRole("dialog", { name: "1 for Second study" })).toBeInTheDocument(); // the last one
    await userEvent.keyboard("c");
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent("the project is at 'synthesis'");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Override" }));
    await userEvent.click(document.body); // leave the form's fields: c typed in a field is just text
    await userEvent.keyboard("c");
    expect(posted(calls, "/projects/demo/appraisal/confirm")).toHaveLength(1);
    expect(within(screen.getByRole("dialog")).getByRole("form", { name: "Your judgement" })).toBeInTheDocument();
  });

  it("shows an item the agent could not judge as needing the person, who judges it with a reason", async () => {
    const left = {
      tool: TOOL,
      studies: [
        study("p-long", [judgement("p-long", "1", { by: "dana", confirms: "x" })], {
          needs_person: [{ item_id: "4", category: null, reason: "the answer 'yes' needs a quote from the paper" }],
        }),
      ],
    };
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, left);
    const grid = await open();
    const cell = within(grid).getByRole("button", { name: "4 for Long study, needs your check" });
    expect(cell).toHaveTextContent("?");
    expect(cell).toHaveAccessibleDescription("Needs you: the agent could not judge this");
    expect(screen.getByRole("region", { name: "Before you approve" })).toHaveTextContent("1 judgement not confirmed or overridden by you");
    const panel = await openCell(/^4 for Long study/);
    expect(within(panel).getByText(/Why: the answer 'yes' needs a quote from the paper/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
    const form = within(panel).getByRole("form", { name: "Your judgement" }); // opens on the person's own judgement
    await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "no");
    await userEvent.type(within(form).getByLabelText("Reason (required)"), "The paper does not say.");
    await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        { by: "dana", study: "p-long", item: "4", judgement: "no", reason: "The paper does not say.", quote: null, paper: null, page: null },
      ]),
    );
  });

  it("shows a person's judgement from before a send-back beside the agent's new draft, to start from (#395)", async () => {
    const before = { judgement: "no", reason: "No control group is described.", quote: null, paper_id: null, page: null, quote_check: null, by: "lee", at: "2026-12-20T10:00:00Z", confirmed: false };
    const redone = {
      tool: TOOL,
      studies: [
        study("p-long", [
          judgement("p-long", "4", { earlier: before }),
          judgement("p-long", "1", { earlier: null }),
          // a person's current judgement shows no earlier one, whatever the server sends
          judgement("p-long", "5", { by: "dana", earlier: before }),
        ]),
      ],
    };
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, redone);
    await open();
    let panel = await openCell(/^1 for Long study/);
    expect(within(panel).queryByRole("region", { name: "The judgement before this draft" })).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    panel = await openCell(/^5 for Long study/);
    expect(within(panel).queryByRole("region", { name: "The judgement before this draft" })).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    panel = await openCell(/^4 for Long study/);
    const was = within(panel).getByRole("region", { name: "The judgement before this draft" });
    expect(within(was).getByRole("heading", { name: "Before this draft: No" })).toBeInTheDocument();
    expect(was).toHaveTextContent("lee's own judgement");
    expect(was).toHaveTextContent("The new draft gives a different answer.");
    expect(within(was).getByText("No control group is described.")).toBeInTheDocument();
    expect(was.querySelector("time")).toHaveAttribute("datetime", "2026-12-20T10:00:00Z");
    // the earlier judgement fills the person's own form; nothing is recorded until they save
    await userEvent.click(within(was).getByRole("button", { name: "Start from it" }));
    const form = within(panel).getByRole("form", { name: "Your judgement" });
    expect(within(form).getByLabelText("Judgement")).toHaveValue("no");
    expect(within(form).getByLabelText("Reason (required)")).toHaveValue("No control group is described.");
    expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([]);
    await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        { by: "dana", study: "p-long", item: "4", judgement: "no", reason: "No control group is described.", quote: null, paper: null, page: null },
      ]),
    );
  });

  it("shows the earlier judgement of an item the agent could not judge this time, and one the person had confirmed (#395)", async () => {
    const agreed = { judgement: "yes", reason: "The paper says so.", quote: "We ran a controlled experiment", paper_id: "p-long", page: 1, quote_check: "exact", by: "lee", at: "2026-12-20T10:00:00Z", confirmed: true };
    const redone = {
      tool: TOOL,
      studies: [
        study("p-long", [judgement("p-long", "1", { earlier: agreed })], {
          needs_person: [{ item_id: "4", category: null, reason: "no valid answer", earlier: { ...agreed, confirmed: false } }],
        }),
      ],
    };
    server("awaiting_review", {}, redone);
    await open();
    let panel = await openCell(/^1 for Long study/);
    let was = within(panel).getByRole("region", { name: "The judgement before this draft" });
    expect(was).toHaveTextContent("lee confirmed the agent's draft of the time");
    expect(was).toHaveTextContent("The new draft gives the same answer.");
    expect(within(was).getByText(/We ran a controlled experiment/)).toHaveTextContent("p. 1");
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    panel = await openCell(/^4 for Long study/);
    was = within(panel).getByRole("region", { name: "The judgement before this draft" });
    expect(was).not.toHaveTextContent(/The new draft gives/); // there is no new answer to compare with
    // the form is open already (the agent could not judge): once the person types, Start from it
    // would replace their words, so it is off until they clear them
    const own = within(panel).getByRole("form", { name: "Your judgement" });
    await userEvent.type(within(own).getByLabelText("Reason (required)"), "My own words");
    expect(within(was).getByRole("button", { name: "Start from it" })).toBeDisabled();
    await userEvent.clear(within(own).getByLabelText("Reason (required)"));
    await userEvent.click(within(was).getByRole("button", { name: "Start from it" }));
    const form = within(panel).getByRole("form", { name: "Your judgement" });
    expect(within(form).getByLabelText("Judgement")).toHaveValue("yes");
    expect(within(form).getByLabelText(/Quote/)).toHaveValue("We ran a controlled experiment");
  });

  it("cites the report an earlier quote came from, and says when that quote was not found (#395)", async () => {
    const other = { judgement: "yes", reason: "The companion paper says so.", quote: "a claim nobody can find", paper_id: "p-two", page: 2, quote_check: "not_found", by: "lee", at: "2026-12-20T10:00:00Z", confirmed: false };
    const redone = { tool: TOOL, studies: [study("p-long", [judgement("p-long", "4", { earlier: other })], { report_ids: ["p-long", "p-two"] })] };
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, redone);
    await open();
    const panel = await openCell(/^4 for Long study/);
    const was = within(panel).getByRole("region", { name: "The judgement before this draft" });
    expect(within(was).getByText(/a claim nobody can find/)).toHaveTextContent("p. 2, Second study"); // not the draft's report
    expect(was).toHaveTextContent(`${CHECK_WORDS.not_found} when it was checked against that report.`);
    await userEvent.click(within(was).getByRole("button", { name: "Start from it" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Save my judgement" }));
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        { by: "dana", study: "p-long", item: "4", judgement: "yes", reason: "The companion paper says so.", quote: "a claim nobody can find", paper: "p-two", page: 2 },
      ]),
    );
  });

  it("cites the draft's report again on Override after Start from it was cancelled (#395)", async () => {
    const other = { judgement: "yes", reason: "The companion paper says so.", quote: "a claim nobody can find", paper_id: "p-two", page: 2, quote_check: "not_found", by: "lee", at: "2026-12-20T10:00:00Z", confirmed: false };
    const redone = { tool: TOOL, studies: [study("p-long", [judgement("p-long", "4", { earlier: other })], { report_ids: ["p-long", "p-two"] })] };
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, redone);
    await open();
    const panel = await openCell(/^4 for Long study/);
    const was = within(panel).getByRole("region", { name: "The judgement before this draft" });
    await userEvent.click(within(was).getByRole("button", { name: "Start from it" }));
    expect(within(panel).getByLabelText("Report")).toHaveValue("p-two");
    await userEvent.click(within(panel).getByRole("button", { name: "Cancel" }));
    await userEvent.click(within(panel).getByRole("button", { name: "Override" }));
    const form = within(panel).getByRole("form", { name: "Your judgement" });
    await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "yes"); // an answer that needs a quote shows the report
    expect(within(form).getByLabelText("Report")).toHaveValue("p-long"); // the draft's quote is from the draft's report
    await userEvent.type(within(form).getByLabelText("Reason (required)"), "The draft's quote says so.");
    await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
    await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/override")).toHaveLength(1));
    expect(posted(calls, "/projects/demo/appraisal/override")[0]).toMatchObject({ item: "4", judgement: "yes", paper: "p-long" });
  });

  it("draws only the grid rows near its view with many studies, and gives focus back to the opened cell (H14-3b)", async () => {
    // every judgement is the agent's, open for the person: j steps from study to study
    const many = { tool: TOOL, studies: Array.from({ length: 400 }, (_, i) => study(`s-${String(i).padStart(3, "0")}`, [judgement(`s-${String(i).padStart(3, "0")}`, "4")])) };
    server("awaiting_review", {}, many);
    const grid = await open();
    const heads = () => within(grid).queryAllByRole("rowheader");
    await waitFor(() => expect(heads().length).toBeGreaterThan(3));
    expect(heads().length).toBeLessThan(60);
    expect(within(grid).getByRole("table")).toHaveAttribute("aria-rowcount", "401");
    const cell = within(grid).getAllByRole("button", { name: /^4 for / })[1];
    const name = cell.getAttribute("aria-label")!;
    await userEvent.click(cell);
    await screen.findByRole("dialog");
    // step on to other studies: focus still goes back to the cell the panel was opened from
    await userEvent.keyboard("j");
    await userEvent.keyboard("j");
    vi.spyOn(HTMLTableSectionElement.prototype, "getBoundingClientRect").mockReturnValue({ top: -56 * 300 } as DOMRect);
    await act(async () => {
      document.dispatchEvent(new Event("scroll"));
      await new Promise((done) => requestAnimationFrame(() => done(null)));
    });
    // the scroll was followed: a study around row 300 is drawn, with its place in the grid
    const far = heads().find((th) => th.textContent?.includes("s-300"));
    expect(far).toBeDefined();
    expect(far!.closest("tr")).toHaveAttribute("aria-rowindex", "302");
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(within(grid).getByRole("button", { name })).toHaveFocus();
  });

  it("corrects a study's design with a reason", async () => {
    const calls = server("awaiting_review", { "POST /projects/demo/appraisal/design": { recorded: {} } });
    const grid = await open();
    const row = within(grid).getAllByRole("rowheader")[1];
    await userEvent.click(within(row).getByRole("button", { name: "Correct design" }));
    const form = within(row).getByRole("form", { name: "Design of Second study" });
    const save = within(form).getByRole("button", { name: "Save design" });
    await userEvent.clear(within(form).getByLabelText("Design"));
    await userEvent.type(within(form).getByLabelText("Design"), "survey");
    expect(save).toBeDisabled(); // a reason is required
    await userEvent.type(within(form).getByLabelText("Why (required)"), "A questionnaire, no intervention.");
    await userEvent.click(save);
    await waitFor(() =>
      expect(posted(calls, "/projects/demo/appraisal/design")).toEqual([
        { by: "dana", study: "p-two", design: "survey", reason: "A questionnaire, no intervention." },
      ]),
    );
    expect(await screen.findByText("The design is corrected.")).toBeInTheDocument();
  });

  it("shows the API's refusal of a design correction and keeps the form", async () => {
    server("awaiting_review", {
      "POST /projects/demo/appraisal/design": { status: 422, body: { detail: "judgements are recorded at 'appraisal'" } },
    });
    const grid = await open();
    const row = within(grid).getAllByRole("rowheader")[0];
    await userEvent.click(within(row).getByRole("button", { name: "Correct design" }));
    const form = within(row).getByRole("form", { name: "Design of Long study" });
    await userEvent.type(within(form).getByLabelText("Why (required)"), "No control group.");
    await userEvent.click(within(form).getByRole("button", { name: "Save design" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("judgements are recorded at 'appraisal'");
    expect(within(row).getByRole("form", { name: "Design of Long study" })).toBeInTheDocument();
  });
  it("keeps Tab inside the panel and gives focus back to the cell that opened it, also after a step (#762)", async () => {
    server("awaiting_review");
    await open();
    // clicking the cell focuses it before the panel opens, as a keyboard user's Enter would
    await userEvent.click(await screen.findByRole("button", { name: /^1 for Long study/ }));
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
    expect(screen.getByRole("button", { name: /^1 for Long study/ })).toHaveFocus();
  });

  describe("beside the grid, where the page has room (#1019)", () => {
    const beside = () => screen.getByRole("region", { name: "The judgement in hand" });
    /** The page is wide: the judgement in hand is on screen (jsdom has no layout of its own). */
    const wide = () =>
      vi.spyOn(HTMLElement.prototype, "getClientRects").mockImplementation(function (this: HTMLElement) {
        return (this.classList.contains("judgement-beside") ? [{}] : []) as unknown as DOMRectList;
      });

    it("starts on the first judgement that needs the person, and shows the one chosen, with no panel over the page", async () => {
      wide();
      server("awaiting_review");
      await open();
      expect(beside()).toHaveTextContent("4 · Long study");
      expect(beside()).toHaveTextContent("a claim of 99% accuracy");
      await userEvent.click(screen.getByRole("button", { name: /^5 for Second study/ }));
      expect(within(beside()).getByRole("heading", { level: 2 })).toHaveTextContent("Was the recruitment strategy appropriate?");
      expect(beside()).toHaveTextContent("No quote: the agent found this not reported");
      expect(beside()).toHaveTextContent("One company is observed over a year.");
      expect(screen.getByRole("button", { name: /^5 for Second study/ })).toHaveAttribute("aria-current", "true");
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    it("confirms there by the button or c, goes on to the next, and moves no study", async () => {
      wide();
      const calls = server("awaiting_review", { "POST /projects/demo/appraisal/confirm": { recorded: {} } });
      const grid = await open();
      await userEvent.click(screen.getByRole("button", { name: /^5 for Second study/ }));
      await userEvent.click(within(beside()).getByRole("button", { name: "Confirm" }));
      await waitFor(() => expect(beside()).toHaveTextContent("1 · Second study"));
      await userEvent.keyboard("c");
      const confirmed = () => posted(calls, "/projects/demo/appraisal/confirm");
      await waitFor(() => expect(confirmed()).toHaveLength(2));
      expect(confirmed()).toEqual([
        { by: "dana", study: "p-two", item: "5" },
        { by: "dana", study: "p-two", item: "1" },
      ]);
      expect(within(grid).getAllByRole("rowheader")[0]).toHaveTextContent("Long study");
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    it("keeps each study's place when its last judgement is confirmed", async () => {
      server("awaiting_review");
      const show = (revision: number) => (
        <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
      );
      const { rerender } = render(show(0));
      const titles = () => screen.getAllByRole("rowheader").map((h) => h.querySelector(".queue-title")?.textContent);
      await screen.findByRole("region", { name: "Judgements by study" });
      expect(titles()).toEqual(["Long study", "Second study", "Done study"]);
      vi.unstubAllGlobals();
      const mine = (s: (typeof VIEW.studies)[number]) =>
        s.study_id === "p-long" ? { ...s, judgements: (s.judgements as object[]).map((j) => ({ ...j, by: "dana" })) } : s;
      server("awaiting_review", {}, { ...VIEW, studies: VIEW.studies.map(mine) });
      rerender(show(1));
      await waitFor(() => expect(screen.getAllByRole("rowheader")[0]).toHaveTextContent("confirmed by dana"));
      expect(titles()).toEqual(["Long study", "Second study", "Done study"]);
    });

    it("shows a refused confirmation there, and only beside its own judgement", async () => {
      wide();
      server("awaiting_review", { "POST /projects/demo/appraisal/confirm": { status: 422, body: { detail: "already a person's judgement" } } });
      await open();
      await userEvent.click(within(beside()).getByRole("button", { name: "Confirm" }));
      expect(await within(beside()).findByRole("alert")).toHaveTextContent("already a person's judgement");
      await userEvent.keyboard("j");
      expect(beside()).toHaveTextContent("1 · Long study");
      expect(within(beside()).queryByRole("alert")).not.toBeInTheDocument();
    });

    it("opens the paper at the quote, and on the person's own judgement for Change it", async () => {
      wide();
      server("awaiting_review");
      await open();
      await userEvent.click(screen.getByRole("button", { name: /^1 for Long study/ }));
      await userEvent.click(within(beside()).getByRole("button", { name: "Show it in the paper" }));
      const panel = await screen.findByRole("dialog", { name: "1 for Long study" });
      expect(within(panel).queryByRole("form", { name: "Your judgement" })).not.toBeInTheDocument();
      await userEvent.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      const change = within(beside()).getByRole("button", { name: "Change it" });
      await userEvent.click(change);
      const form = within(await screen.findByRole("dialog")).getByRole("form", { name: "Your judgement" });
      await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "yes");
      expect(within(form).getByLabelText("Quote")).toHaveValue("We ran a controlled experiment");
      await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close" }));
      await waitFor(() => expect(change).toHaveFocus());
    });

    it("shows the judgement saved from Change it, not an empty form, when nothing else needs the person", async () => {
      wide();
      const saved = { current: judgement("p-long", "1", { by: "dana", confirms: "x" }) };
      const view = () => ({ tool: TOOL, studies: [study("p-long", [saved.current])] });
      server("awaiting_review", { "POST /projects/demo/appraisal/override": { recorded: {} } }, view());
      const show = (revision: number) => (
        <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
      );
      const { rerender } = render(show(0));
      await userEvent.click(await screen.findByRole("button", { name: "Change it" }));
      const form = within(await screen.findByRole("dialog")).getByRole("form", { name: "Your judgement" });
      await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "no");
      await userEvent.type(within(form).getByLabelText("Reason (required)"), "It is an opinion piece.");
      await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
      await screen.findByText("Your judgement is recorded.");
      // the server keeps every judgement: the new one has an id of its own, so the panel is drawn anew
      saved.current = judgement("p-long", "1", { id: "new", by: "dana", judgement: "no", reason: "It is an opinion piece.", quote: null, page: null, quote_check: null });
      vi.unstubAllGlobals();
      server("awaiting_review", {}, view());
      rerender(show(1));
      await waitFor(() => expect(beside()).toHaveTextContent("It is an opinion piece.")); // the reload has come
      const panel = screen.getByRole("dialog");
      expect(within(panel).getByText("It is an opinion piece.")).toBeInTheDocument();
      expect(within(panel).queryByRole("form", { name: "Your judgement" })).not.toBeInTheDocument();
    });

    it("draws the row of the study chosen last in a long grid, also with a design form open", async () => {
      wide();
      const id = (i: number) => `s-${String(i).padStart(3, "0")}`;
      // only the first and the 300th study need the person
      const many = Array.from({ length: 400 }, (_, i) => study(id(i), [judgement(id(i), "4", i === 0 || i === 299 ? {} : { by: "dana", confirms: "x" })]));
      const mixed = [...many.slice(0, 299).map((s, i) => (i === 0 ? { ...s, judgements: [judgement(id(0), "4"), judgement(id(0), "5")] } : s)), ...many.slice(299)];
      server("awaiting_review", {}, { tool: TOOL, studies: mixed });
      const grid = await open();
      await userEvent.click(within(beside()).getByRole("button", { name: "Correct design" }));
      vi.spyOn(HTMLTableSectionElement.prototype, "getBoundingClientRect").mockReturnValue({ top: -56 * 300 } as DOMRect);
      await act(async () => {
        document.dispatchEvent(new Event("scroll"));
        await new Promise((done) => requestAnimationFrame(() => done(null)));
      });
      expect(within(grid).getByRole("button", { name: /^4 for s-000/ })).toBeInTheDocument(); // the form's row
      await userEvent.click(screen.getByRole("button", { name: "Go to the next" }));
      expect(within(beside()).getByRole("heading", { level: 2 })).toHaveTextContent("Was the recruitment strategy appropriate?");
      expect(grid.querySelector('[aria-current="true"]')).toHaveAccessibleName(/^5 for s-000/);
      await userEvent.click(screen.getByRole("button", { name: "Go to the next" }));
      expect(beside()).toHaveTextContent("4 · s-299");
      expect(grid.querySelector('[aria-current="true"]')).toHaveAccessibleName(/^4 for s-299/);
    });

    it("keeps the judgement in hand when a colleague confirms it, so Confirm never lands on another", async () => {
      wide();
      const calls = server("awaiting_review");
      const show = (revision: number) => (
        <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
      );
      const { rerender } = render(show(0));
      await screen.findByRole("region", { name: "Judgements by study" });
      expect(beside()).toHaveTextContent("4 · Long study");
      const theirs = VIEW.studies.map((s) => (s.study_id === "p-long" ? { ...s, judgements: [judgement("p-long", "4", { by: "lee", confirms: "x" }), judgement("p-long", "1")] } : s));
      vi.unstubAllGlobals();
      server("awaiting_review", {}, { ...VIEW, studies: theirs });
      rerender(show(1));
      await waitFor(() => expect(beside()).toHaveTextContent("Confirmed by lee."));
      expect(beside()).toHaveTextContent("4 · Long study");
      await userEvent.keyboard("c");
      expect(calls.filter((c) => c.method === "POST")).toEqual([]);
    });

    it("goes to the next from what blocks approval: beside the grid, or in the panel without room", async () => {
      const room = wide();
      server("awaiting_review");
      await open();
      const next = screen.getByRole("button", { name: "Go to the next" });
      await userEvent.click(next);
      expect(beside()).toHaveTextContent("1 · Long study");
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      room.mockRestore();
      await userEvent.click(next);
      expect(await screen.findByRole("dialog", { name: "5 for Long study" })).toBeInTheDocument();
    });

    it("confirms nothing by key when the judgement in hand is not on screen", async () => {
      const calls = server("awaiting_review");
      await open();
      await userEvent.keyboard("c");
      expect(calls.filter((c) => c.method === "POST")).toEqual([]);
    });
  });

  describe("study by study (#1026)", () => {
    async function openStudies(routes: Record<string, Route> = {}, view: unknown = VIEW) {
      const calls = server("awaiting_review", routes, view);
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("button", { name: "Study by study" }));
      return calls;
    }
    const list = () => screen.getByRole("region", { name: "Study list" });
    const judgements = (title: string) => screen.getByRole("region", { name: `Judgements of ${title}` });
    const inHand = () => document.querySelector('.paper-question[aria-pressed="true"]');

    it("lists the studies with what each waits for, and shows the one in hand beside its paper", async () => {
      await openStudies();
      expect(within(list()).getAllByRole("button").map((b) => b.textContent)).toEqual([
        "Long studyQuote check failed · 3 to confirm",
        "Second study2 to confirm",
        "Done studyconfirmed by dana",
      ]);
      // the tool's order, each on its line; the one in hand opened
      expect(within(judgements("Long study")).getAllByRole("listitem").map((li) => li.querySelector(".crit-id")?.textContent)).toEqual(["1", "4", "5"]);
      // the judgement that was in hand beside the table stays in hand
      expect(inHand()).toHaveTextContent("4 Was the research design appropriate?");
      expect(await screen.findByText(/The quote could not be found on page 1/)).toBeInTheDocument();
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: /^1 / }));
      expect(await screen.findByText("The quote is highlighted below.")).toBeInTheDocument();
      await userEvent.click(within(list()).getByRole("button", { name: /^Second study/ }));
      expect(inHand()).toHaveTextContent("1 Is the paper based on research?");
      expect(judgements("Second study")).toHaveTextContent("One company is observed over a year.");
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Judgements by study" })).not.toBeInTheDocument();
    });

    it("remembers the choice of view", async () => {
      await openStudies();
      expect(localStorage.getItem("literate.appraisal.layout")).toBe("studies");
      await userEvent.click(screen.getByRole("button", { name: "Table" }));
      expect(await screen.findByRole("region", { name: "Judgements by study" })).toBeInTheDocument();
      expect(localStorage.getItem("literate.appraisal.layout")).toBe("table");
    });

    it("confirms within the study, by the button or c, and Go to the next leads on to the next study", async () => {
      const calls = await openStudies({ "POST /projects/demo/appraisal/confirm": { recorded: {} } });
      await userEvent.click(within(list()).getByRole("button", { name: /^Second study/ }));
      await userEvent.click(within(judgements("Second study")).getByRole("button", { name: "Confirm" }));
      await waitFor(() => expect(inHand()).toHaveTextContent("5 Was the recruitment strategy appropriate?"));
      expect(inHand()).toHaveFocus(); // the button that was pressed is gone
      await userEvent.keyboard("c");
      const confirmed = () => posted(calls, "/projects/demo/appraisal/confirm");
      await waitFor(() => expect(confirmed()).toEqual([
        { by: "dana", study: "p-two", item: "1" },
        { by: "dana", study: "p-two", item: "5" },
      ]));
      // the server of this test keeps them open, so it goes round within the study, never out of it
      await waitFor(() => expect(inHand()).toHaveTextContent("1 Is the paper based on research?"));
      expect(judgements("Second study")).toBeInTheDocument();
      const next = screen.getByRole("button", { name: "Go to the next" });
      await userEvent.click(next);
      await userEvent.click(next);
      expect(judgements("Long study")).toBeInTheDocument();
      expect(inHand()).toHaveFocus();
    });

    it("stays with the study, and keeps its place, when its last judgement is confirmed", async () => {
      localStorage.setItem("literate.appraisal.layout", "studies");
      const one = (by: string) => ({ tool: TOOL, studies: [study("p-long", [judgement("p-long", "1", { by, id: by })]), study("p-two", [judgement("p-two", "1")])] });
      server("awaiting_review", { "POST /projects/demo/appraisal/confirm": { recorded: {} } }, one("appraisal-agent"));
      const show = (revision: number) => (
        <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
      );
      const { rerender } = render(show(0));
      await userEvent.click(await screen.findByRole("button", { name: "Confirm" }));
      await screen.findByText("Confirmed.");
      vi.unstubAllGlobals();
      server("awaiting_review", {}, one("dana"));
      rerender(show(1));
      await waitFor(() => expect(judgements("Long study")).toHaveTextContent("Judged by dana."));
      expect(within(list()).getAllByRole("button").map((b) => b.querySelector(".queue-title")?.textContent)).toEqual(["Long study", "Second study"]);
      expect(inHand()).toHaveFocus();
    });

    it("writes the person's own judgement beside the paper, and holds the study until it is saved", async () => {
      const calls = await openStudies({ "POST /projects/demo/appraisal/override": { recorded: {} }, "POST /projects/demo/appraisal/confirm": { recorded: {} } });
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: /^1 / }));
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: "Change it" }));
      const form = screen.getByRole("form", { name: "Your judgement" });
      expect(screen.getByText("Save or cancel your judgement to change study.")).toBeInTheDocument();
      expect(within(list()).getByRole("button", { name: /^Second study/ })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Table" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Go to the next" })).toBeDisabled();
      (document.activeElement as HTMLElement).blur();
      const was = inHand()?.textContent;
      await userEvent.keyboard("cj");
      expect(calls.filter((c) => c.method === "POST")).toEqual([]);
      expect(inHand()?.textContent).toBe(was);
      await userEvent.selectOptions(within(form).getByLabelText("Judgement"), "yes");
      await userEvent.type(within(form).getByLabelText("Reason (required)"), "It says so on page 1.");
      const text = await screen.findByText(/with twelve teams/);
      vi.spyOn(window, "getSelection").mockReturnValue({ toString: () => "with twelve teams", anchorNode: text.firstChild } as unknown as Selection);
      await userEvent.click(screen.getByRole("button", { name: "Use selected text as the quote" }));
      expect(within(form).getByLabelText("Quote")).toHaveValue("with twelve teams");
      await userEvent.click(within(form).getByRole("button", { name: "Save my judgement" }));
      await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        { by: "dana", study: "p-long", item: "1", judgement: "yes", reason: "It says so on page 1.", quote: "with twelve teams", paper: "p-long", page: 1 },
      ]));
      await waitFor(() => expect(screen.queryByRole("form", { name: "Your judgement" })).not.toBeInTheDocument());
      expect(within(list()).getByRole("button", { name: /^Second study/ })).toBeEnabled();
    });

    /** The page alone, so a test decides when it reloads and with what. */
    async function reloadable(routes: Record<string, Route> = {}) {
      localStorage.setItem("literate.appraisal.layout", "studies");
      const calls = server("awaiting_review", routes);
      const show = (revision: number) => (
        <AppraisalPage slug="demo" person="dana" status={status("awaiting_review")} revision={revision} onChanged={() => {}} />
      );
      const { rerender } = render(show(0));
      await screen.findByRole("region", { name: "Judgements of Long study" });
      /** Reload with these items of the long study confirmed by ``by``. */
      const reload = async (by: string, ...items: string[]) => {
        vi.unstubAllGlobals();
        const studies = VIEW.studies.map((s) =>
          s.study_id !== "p-long" ? s : { ...s, judgements: (s.judgements as ReturnType<typeof judgement>[]).map((j) => (items.includes(j.item_id) ? { ...j, id: `${j.id}-2`, by, confirms: "x" } : j)) },
        );
        const after = server("awaiting_review", routes, { ...VIEW, studies });
        rerender(show(1));
        const left = 3 - items.length;
        await waitFor(() => expect(within(list()).getByRole("button", { name: /^Long study/ })).toHaveTextContent(left ? `${left} to confirm` : `confirmed by ${by}`));
        return after;
      };
      return { calls, reload };
    }

    describe("a run the person watches (#1029)", () => {
      type Judged = (typeof VIEW)["studies"];
      const [done, two, long] = VIEW.studies;
      /** The page during a run that has judged ``partly``; ``turn`` draws it with another status and answer. */
      async function watching(partly: Judged) {
        localStorage.setItem("literate.appraisal.layout", "studies");
        server("drafting", {}, { ...VIEW, studies: partly });
        const show = (state: ProjectStatus["status"], revision: number) => (
          <AppraisalPage slug="demo" person="dana" status={status(state)} revision={revision} onChanged={() => {}} />
        );
        const { rerender } = render(show("drafting", 0));
        await screen.findByRole("region", { name: "Judgements of Second study" });
        let revision = 0;
        return async (state: ProjectStatus["status"], studies: Judged) => {
          vi.unstubAllGlobals();
          const calls = server(state, {}, { ...VIEW, studies });
          revision += 1;
          rerender(show(state, revision));
          await waitFor(() => expect(within(list()).getAllByRole("button")).toHaveLength(studies.length));
          return calls;
        };
      }

      it("starts on the first study of the list when the run ends, and stays there from then on", async () => {
        const turn = await watching([done, two]);
        // nothing can be recorded while the judgement in hand may still change
        expect(screen.queryByRole("button", { name: /^Confirm/ })).toBeNull();
        await turn("awaiting_review", VIEW.studies); // the long study has a quote that was not found
        expect(await screen.findByRole("region", { name: "Judgements of Long study" })).toBeInTheDocument();
        expect(await screen.findByRole("button", { name: "Confirm all for this study" })).toBeEnabled();
        // the run is over: a study that is more urgent now changes nothing in hand
        const calmer = { ...long, judgements: (long.judgements as ReturnType<typeof judgement>[]).map((j) => ({ ...j, by: "lee", confirms: "x" })) } as Judged[number];
        await turn("awaiting_review", [done, two, calmer]);
        await waitFor(() => expect(within(list()).getByRole("button", { name: /^Long study/ })).toHaveTextContent("confirmed by lee"));
        expect(judgements("Long study")).toBeInTheDocument();
      });

      it("keeps the judgement the person chose during the run", async () => {
        const turn = await watching([done, two]);
        await userEvent.click(within(list()).getByRole("button", { name: /^Done study/ }));
        await turn("awaiting_review", VIEW.studies);
        expect(judgements("Done study")).toBeInTheDocument();
        expect(screen.queryByRole("region", { name: "Judgements of Long study" })).toBeNull();
      });
    });

    it("saves a person's judgement to the item its form was opened on, also after a reload that confirmed it", async () => {
      const { reload } = await reloadable({ "POST /projects/demo/appraisal/override": { recorded: {} } });
      // nothing was chosen: the first judgement that needs the person is in hand
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: "Change it" }));
      expect(screen.getByRole("button", { name: "Confirm all for this study" })).toBeDisabled();
      await userEvent.selectOptions(screen.getByLabelText("Judgement"), "no");
      await userEvent.type(screen.getByLabelText("Reason (required)"), "It is an opinion piece.");
      const after = await reload("lee", "1", "5"); // a colleague confirmed two; 4 is now the first left
      expect(inHand()).toHaveTextContent("1 Is the paper based on research?");
      expect(screen.getByLabelText("Reason (required)")).toHaveValue("It is an opinion piece.");
      await userEvent.click(screen.getByRole("button", { name: "Save my judgement" }));
      await waitFor(() => expect(posted(after, "/projects/demo/appraisal/override")).toMatchObject([{ study: "p-long", item: "1", judgement: "no" }]));
    });

    it("stays with the study, and the open form, when all of it is confirmed elsewhere", async () => {
      const { reload } = await reloadable();
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: "Change it" }));
      await userEvent.type(screen.getByLabelText("Reason (required)"), "Mine.");
      await reload("lee", "1", "4", "5");
      expect(within(judgements("Long study")).getByLabelText("Reason (required)")).toHaveValue("Mine.");
    });

    it("stays with the study after Confirm all on a page just opened", async () => {
      const { reload } = await reloadable({ "POST /projects/demo/appraisal/confirm-study": { recorded: [{}, {}, {}], skipped: [] } });
      await userEvent.click(screen.getByRole("button", { name: "Confirm all for this study" }));
      await screen.findByText(/Confirmed 3 judgements of Long study/);
      await reload("dana", "1", "4", "5");
      expect(judgements("Long study")).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Judgements of Second study" })).not.toBeInTheDocument();
    });

    it("shows each judgement's answer on its line, with the mark for a failed quote", async () => {
      await openStudies();
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: /^1 / }));
      const lines = within(judgements("Long study")).getAllByRole("listitem");
      expect(lines[1].querySelector(".verdict")).toHaveTextContent("Yes!");
      expect(lines[2].querySelector(".verdict")).toHaveTextContent("Non/r");
    });

    it("keeps the form, with the reason, when the server refuses it", async () => {
      await openStudies({ "POST /projects/demo/appraisal/override": { status: 422, body: { detail: "that quote is not on page 1" } } });
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: "Change it" }));
      await userEvent.selectOptions(screen.getByLabelText("Judgement"), "no");
      await userEvent.type(screen.getByLabelText("Reason (required)"), "No.");
      await userEvent.click(screen.getByRole("button", { name: "Save my judgement" }));
      expect(await within(judgements("Long study")).findByRole("alert")).toHaveTextContent("that quote is not on page 1");
      expect(screen.getByLabelText("Reason (required)")).toHaveValue("No.");
    });

    it("judges what the agent could not, and starts from an earlier judgement with its own report (#395)", async () => {
      const earlier = { judgement: "yes", reason: "Said before.", quote: "Results follow.", paper_id: "p-two", page: 2, quote_check: "exact", by: "dana", at: "2026-12-01T10:00:00Z", confirmed: false };
      const calls = await openStudies(
        { "POST /projects/demo/appraisal/override": { recorded: {} } },
        { tool: TOOL, studies: [study("p-long", [], { report_ids: ["p-long", "p-two"], needs_person: [{ item_id: "4", category: null, reason: "no quote was given", earlier }] })] },
      );
      const mine = judgements("Long study");
      expect(mine).toHaveTextContent("Why: no quote was given.");
      expect(within(mine).queryByRole("button", { name: "Confirm" })).not.toBeInTheDocument();
      expect(within(mine).getByRole("button", { name: "Give your judgement" })).toBeEnabled();
      await userEvent.click(within(mine).getByRole("button", { name: "Start from it" }));
      expect(within(mine).getByLabelText("Report")).toHaveValue("p-two");
      await userEvent.click(within(mine).getByRole("button", { name: "Save my judgement" }));
      await waitFor(() => expect(posted(calls, "/projects/demo/appraisal/override")).toEqual([
        { by: "dana", study: "p-long", item: "4", judgement: "yes", reason: "Said before.", quote: "Results follow.", paper: "p-two", page: 2 },
      ]));
    });

    it("lets a read-only member look and record nothing", async () => {
      server("awaiting_review");
      asReadOnlyMember();
      render(<StageView slug="demo" person="rita" />);
      await userEvent.click(await screen.findByRole("button", { name: "Study by study" }));
      await userEvent.click(within(judgements("Long study")).getByRole("button", { name: /^4 / }));
      expect(judgements("Long study")).toHaveTextContent("a claim of 99% accuracy");
      expect(within(judgements("Long study")).getByRole("button", { name: "Confirm" })).toBeDisabled();
      expect(within(judgements("Long study")).getByRole("button", { name: "Change it" })).toBeDisabled();
    });
  });
});
