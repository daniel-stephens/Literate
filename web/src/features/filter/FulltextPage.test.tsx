import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FulltextReport, ProjectStatus } from "../../api";
import { OWN_MODEL_NEEDED, RunHeld } from "../../access";
import { FilterSteps } from "./FulltextPage";
import { fulltextBlockers, fulltextRows } from "./fulltextView";

const SYSTEMATIC = ["project", "scoping", "gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis", "done"];

function status(checkpoint: string, state: ProjectStatus["status"] = "drafting"): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "systematic",
    settings_bundle: "systematic",
    protocol_version: 1,
    checkpoint,
    checkpoints: SYSTEMATIC,
    status: state,
    done: false,
    papers: 4,
    decisions: 0,
    answers: 0,
    spent_usd: 0,
    send_back_notes: [],
  };
}

const CRITERIA = [
  { id: "I1", kind: "inclusion", text: "Evaluates an LLM" },
  { id: "E1", kind: "exclusion", text: "Not in English" },
];

const LIBRARY = [
  { id: "p-a", title: "Agent excluded" },
  { id: "p-b", title: "Waiting report" },
  { id: "p-c", title: "Preprint version" },
  { id: "p-d", title: "Journal version" },
];

const agent = (paper_id: string, decision: string, criterion = "I1") => ({
  paper_id,
  stage: "filter.fulltext",
  decision,
  criterion,
  confidence: 0.8,
  reason: `the agent's reason for ${paper_id}`,
  by: "fulltext-agent",
  checks: [{ id: "E1", verdict: "met", reason: "written in French" }],
});

const REPORTS: FulltextReport[] = [
  { paper: "p-a", retrieval: "retrieved", study: "p-a", agent: agent("p-a", "exclude", "E1") as never, final: { decision: agent("p-a", "exclude", "E1") as never, source: "agent" } },
  { paper: "p-b", retrieval: "waiting", study: "p-b", agent: null, final: null },
  { paper: "p-c", retrieval: "retrieved", study: "p-c", agent: null, final: null },
  { paper: "p-d", retrieval: "retrieved", study: "p-d", agent: null, final: null },
];

const COUNTS = {
  sought: 4,
  not_retrieved: 0,
  assessed: 1,
  excluded: { E1: 1 },
  unsure: 0,
  undecided: 3,
  included_reports: 0,
  included_studies: 0,
};

type Call = { method: string; path: string; body: unknown };

function server(
  reports = REPORTS,
  counts: unknown = COUNTS,
  job: unknown = { id: "j1", state: "done", result: { ok: true } },
  after: FulltextReport[] | null = null, // what the server says once anything was posted
) {
  let changed = false;
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      const key = `${method} ${path}`;
      if (key === "GET /projects/demo/fulltext") return json({ reports: changed && after ? after : reports, counts });
      if (key === "GET /projects/demo/papers") return json({ papers: LIBRARY });
      if (key === "GET /projects/demo/checkpoints/filter") return json({ criteria: CRITERIA, decisions: [], human_decisions: [] });
      if (key === "POST /projects/demo/fulltext/run") return json({ job_id: "j1" }, 202);
      if (key === "GET /projects/demo/jobs/j1") return json(job);
      if (method === "POST" && path.startsWith("/projects/demo/fulltext/")) {
        changed = true;
        return json({});
      }
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

function page(checkpoint = "filter.fulltext", state: ProjectStatus["status"] = "drafting", person = "dana") {
  return render(<FilterSteps slug="demo" person={person} status={status(checkpoint, state)} revision={0} onChanged={() => {}} />);
}

const posted = (calls: Call[], suffix: string) => calls.filter((c) => c.method === "POST" && c.path.endsWith(suffix));

afterEach(() => vi.unstubAllGlobals());

describe("the Filter page's two steps (H8-3)", () => {
  it("opens on Full text at filter.fulltext and switches to Title & abstract", async () => {
    server();
    page();
    const tabs = screen.getByRole("tablist", { name: "Screening steps" });
    expect(within(tabs).getByRole("tab", { name: "Full text" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("region", { name: "Full-text counts" })).toBeInTheDocument();
    await userEvent.click(within(tabs).getByRole("tab", { name: "Title & abstract" }));
    expect(within(tabs).getByRole("tab", { name: "Title & abstract" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("region", { name: "Full-text counts" })).not.toBeInTheDocument();
  });

  it("says full text comes later before title and abstract is approved", async () => {
    server();
    page("filter");
    await userEvent.click(screen.getByRole("tab", { name: "Full text" }));
    expect(screen.getByText(/Full text comes after you approve/)).toBeInTheDocument();
  });

  it("shows one step, without tabs, for a review type without full text", () => {
    server();
    render(
      <FilterSteps slug="demo" person="dana" status={{ ...status("filter"), checkpoints: undefined }} revision={0} onChanged={() => {}} />,
    );
    expect(screen.queryByRole("tablist", { name: "Screening steps" })).not.toBeInTheDocument();
  });
});

describe("the Full text step (H8-3)", () => {
  it("shows the PRISMA 2020 counts, with exclusions by reason", async () => {
    server(REPORTS, { ...COUNTS, not_retrieved: 2, included_reports: 3, included_studies: 2 });
    page();
    const counts = await screen.findByRole("region", { name: "Full-text counts" });
    const value = (label: string) => within(counts).getByText(label).nextElementSibling?.textContent;
    expect(value("Reports sought for retrieval")).toBe("4");
    expect(value("Reports not retrieved")).toBe("2");
    expect(value("Reports assessed for eligibility")).toBe("1");
    expect(value("Excluded: E1 Not in English")).toBe("1");
    expect(value("Reports included")).toBe("3");
    expect(value("Studies included")).toBe("2");
  });

  it("uses the paper table with full-text chips and flags", async () => {
    server();
    page();
    const table = await screen.findByRole("region", { name: "Papers" });
    expect(within(table).getByRole("button", { name: /Waiting for the PDF 1/ })).toBeInTheDocument();
    expect(within(table).getByText("No PDF")).toBeInTheDocument();
    expect(within(table).getByText("Agent: Exclude")).toBeInTheDocument();
  });

  it("runs the full-text agent", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Resume the full-text agent" }));
    await waitFor(() => expect(posted(calls, "/fulltext/run")).toHaveLength(1));
  });

  it("offers Run before the agent has read any report, and shows why a run failed", async () => {
    const calls = server(
      REPORTS.map((r) => ({ ...r, agent: null, final: null })),
      COUNTS,
      { id: "j1", state: "failed", error: "waiting: 1 report has no text" },
    );
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Run the full-text agent" }));
    expect(await screen.findByRole("alert", {}, { timeout: 5000 })).toHaveTextContent("waiting: 1 report has no text");
    expect(posted(calls, "/fulltext/run")).toHaveLength(1);
  });

  it("holds the full-text agent, with the reason, without a model connection (#995)", async () => {
    const calls = server();
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <FilterSteps slug="demo" person="dana" status={status("filter.fulltext", "drafting")} revision={0} onChanged={() => {}} />
      </RunHeld.Provider>,
    );
    const run = await screen.findByRole("button", { name: "Resume the full-text agent" });
    expect(run).toBeDisabled();
    expect(run).toHaveAttribute("title", OWN_MODEL_NEEDED);
    expect(posted(calls, "/fulltext/run")).toEqual([]);
  });

  it("offers no run while full text awaits review or is approved", async () => {
    server();
    const { unmount } = page("filter.fulltext", "awaiting_review");
    await screen.findByRole("region", { name: "Full-text counts" });
    expect(screen.queryByRole("button", { name: /full-text agent/ })).not.toBeInTheDocument();
    unmount();
    page("filter.fulltext", "approved");
    await screen.findByRole("region", { name: "Full-text counts" });
    expect(screen.queryByRole("button", { name: /full-text agent/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Before you approve" })).not.toBeInTheDocument();
  });

  it("confirms the agent's decision", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Agent excluded/ }));
    await userEvent.click(screen.getByRole("button", { name: "Agree with the agent" }));
    await waitFor(() => expect(posted(calls, "/fulltext/confirmations")).toHaveLength(1));
    expect(posted(calls, "/fulltext/confirmations")[0].body).toEqual({ by: "dana", papers: ["p-a"] });
  });

  it("records an exclusion with exactly one protocol reason", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Journal version/ }));
    await userEvent.click(screen.getByRole("radio", { name: "Exclude" }));
    const save = screen.getByRole("button", { name: "Save decision" });
    await userEvent.type(screen.getByRole("textbox", { name: "Reason" }), "the full text is in French");
    expect(save).toBeDisabled(); // no reason picked yet
    await userEvent.click(screen.getByRole("radio", { name: /Not in English/ }));
    await userEvent.click(screen.getByRole("radio", { name: /Evaluates an LLM/ })); // radios: one reason only
    await userEvent.click(save);
    await waitFor(() => expect(posted(calls, "/fulltext/decisions")).toHaveLength(1));
    expect(posted(calls, "/fulltext/decisions")[0].body).toEqual({
      by: "dana",
      paper: "p-d",
      decision: "exclude",
      criterion: "I1",
      reason: "the full text is in French",
    });
  });

  it("records an exclusion for another reason, in words", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Journal version/ }));
    await userEvent.click(screen.getByRole("radio", { name: "Exclude" }));
    await userEvent.click(screen.getByRole("radio", { name: /Other: no protocol criterion/ }));
    await userEvent.type(screen.getByRole("textbox", { name: "The reason, in words" }), "a retracted paper");
    await userEvent.click(screen.getByRole("button", { name: "Save decision" }));
    await waitFor(() => expect(posted(calls, "/fulltext/decisions")).toHaveLength(1));
    expect(posted(calls, "/fulltext/decisions")[0].body).toMatchObject({ criterion: "other", reason: "a retracted paper" });
  });

  it("shows a not-retrieved report without a decision form", async () => {
    server([{ ...REPORTS[1], retrieval: "not_retrieved" }]);
    page();
    expect(await screen.findByText("Not retrieved", { selector: ".chip" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save decision" })).not.toBeInTheDocument();
    expect(screen.getByText(/Marked not retrieved: it is not assessed/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Mark retrieved after all" })).toBeInTheDocument();
  });

  it("shows a person's decision and lets them change it to include", async () => {
    const mine = { ...agent("p-d", "exclude", "other"), by: "dana", reason: "a retracted paper" };
    const calls = server([{ ...REPORTS[3], final: { decision: mine as never, source: "person" } }]);
    page();
    const panel = await screen.findByRole("region", { name: "Your decision" });
    expect(panel).toHaveTextContent("Reason: other reason · by dana");
    expect(panel).toHaveTextContent("a retracted paper");
    await userEvent.click(within(panel).getByRole("button", { name: "Change" }));
    await userEvent.click(within(panel).getByRole("radio", { name: "Include" }));
    expect(within(panel).queryByRole("group", { name: "Excluded for one reason" })).not.toBeInTheDocument();
    await userEvent.type(within(panel).getByRole("textbox", { name: "Reason" }), "the retraction was withdrawn");
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() => expect(posted(calls, "/fulltext/decisions")).toHaveLength(1));
    expect(posted(calls, "/fulltext/decisions")[0].body).toMatchObject({ decision: "include", criterion: "manual" });
  });

  it("closes the form and shows the new decision once a change is saved", async () => {
    const mine = { ...agent("p-d", "exclude", "other"), by: "dana", reason: "a retracted paper" };
    const now = { ...mine, decision: "include", criterion: "manual", reason: "the retraction was withdrawn" };
    server([{ ...REPORTS[3], final: { decision: mine as never, source: "person" } }], COUNTS, undefined, [
      { ...REPORTS[3], final: { decision: now as never, source: "person" } },
    ]);
    page();
    const panel = await screen.findByRole("region", { name: "Your decision" });
    await userEvent.click(within(panel).getByRole("button", { name: "Change" }));
    await userEvent.click(within(panel).getByRole("radio", { name: "Include" }));
    await userEvent.type(within(panel).getByRole("textbox", { name: "Reason" }), "the retraction was withdrawn");
    await userEvent.click(within(panel).getByRole("button", { name: "Save decision" }));
    await waitFor(() =>
      expect(screen.getByRole("region", { name: "Your decision" })).toHaveTextContent("the retraction was withdrawn"),
    );
    expect(screen.queryByRole("button", { name: "Save decision" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
  });

  it("does not preselect an agent's reason the protocol no longer has", async () => {
    const gone = agent("p-a", "exclude", "E9");
    server([{ ...REPORTS[0], agent: gone as never, final: { decision: gone as never, source: "agent" } }]);
    page();
    await userEvent.click(await screen.findByRole("radio", { name: "Exclude" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Reason" }), "out of scope");
    expect(screen.getByRole("button", { name: "Save decision" })).toBeDisabled();
  });

  it("marks a report not retrieved, with a reason", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Waiting report/ }));
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    const submit = screen.getByRole("button", { name: "Mark not retrieved" });
    expect(submit).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox", { name: "Why it could not be retrieved" }), "no access");
    await userEvent.click(submit);
    await waitFor(() => expect(posted(calls, "/fulltext/retrievals")).toHaveLength(1));
    expect(posted(calls, "/fulltext/retrievals")[0].body).toEqual({
      by: "dana",
      paper: "p-b",
      status: "not_retrieved",
      reason: "no access",
    });
  });

  it("links reports of one study and names the primary report", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    await userEvent.click(within(screen.getByRole("group", { name: "Primary report" })).getByRole("radio", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/fulltext/studies")[0].body).toEqual({ by: "dana", reports: ["p-c", "p-d"], primary: "p-d" });
  });

  it("marks a not-retrieved report retrieved after all", async () => {
    const calls = server([{ ...REPORTS[1], retrieval: "not_retrieved" }]);
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Mark retrieved after all" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Why it is retrieved now" }), "the authors sent it");
    await userEvent.click(screen.getByRole("button", { name: "Mark retrieved" }));
    await waitFor(() => expect(posted(calls, "/fulltext/retrievals")).toHaveLength(1));
    expect(posted(calls, "/fulltext/retrievals")[0].body).toMatchObject({ status: "retrieved", reason: "the authors sent it" });
  });

  it("closes the retrieval form once the report is marked not retrieved", async () => {
    server(REPORTS, COUNTS, undefined, REPORTS.map((r) => (r.paper === "p-b" ? { ...r, retrieval: "not_retrieved" as const } : r)));
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Waiting report/ }));
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Why it could not be retrieved" }), "no access");
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    expect(await screen.findByRole("button", { name: "Mark retrieved after all" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /retrieved/ })).not.toBeInTheDocument();
  });

  it("shows a study's current primary report after the first one was relinked away (#414)", async () => {
    // study "p-a" held p-a, p-c and p-d; p-a was then linked into another study ("p-z"), so the
    // study keeps the id "p-a" with p-c as its primary report now
    const moved = REPORTS.map((r) =>
      r.paper === "p-c" || r.paper === "p-d"
        ? { ...r, study: "p-a", primary_report: "p-c" }
        : r.paper === "p-a"
          ? { ...r, study: "p-z", primary_report: "p-z" }
          : r,
    );
    server(moved);
    page();
    const lead = await screen.findByRole("button", { name: /Preprint version/ });
    const follower = screen.getByRole("button", { name: /Journal version/ });
    // exactly the report the server names is flagged as the study's primary one
    expect(lead).toHaveTextContent("Primary report");
    expect(follower).toHaveTextContent("Linked report");
    expect(follower).not.toHaveTextContent("Primary report");
    await userEvent.click(follower);
    const study = await screen.findByRole("region", { name: "Study" });
    expect(study).toHaveTextContent("One of 2 reports");
    expect(study).toHaveTextContent("Primary report: Preprint version.");
    expect(study).not.toHaveTextContent("Agent excluded"); // p-a is no longer of this study
    // the link form starts from the study as it is: its current primary chosen, nothing to save
    await userEvent.click(within(study).getByRole("button", { name: "Link to study" }));
    expect(screen.getByRole("radio", { name: "Preprint version" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Link the reports" })).toBeDisabled();
  });

  it("reads a server that does not send the primary report as before", async () => {
    const linked = REPORTS.map((r) => (r.paper === "p-c" || r.paper === "p-d" ? { ...r, study: "p-d" } : r));
    server(linked);
    page();
    expect(await screen.findByRole("button", { name: /Journal version/ })).toHaveTextContent("Primary report");
    expect(screen.getByRole("button", { name: /Preprint version/ })).toHaveTextContent("Linked report");
  });

  it("keeps the reports on screen when a reload fails, says why, and clears it on the next one", async () => {
    // the page loads with useLoad: a failed reload keeps what is shown
    server();
    const { rerender } = page();
    const rows = () => screen.getAllByRole("button", { name: /Preprint version|Journal version/ });
    await screen.findByRole("button", { name: /Preprint version/ });
    const good = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) =>
      String(url).endsWith("/projects/demo/fulltext")
        ? new Response(JSON.stringify({ detail: "the database is away" }), { status: 503 })
        : good(url, init),
    ));
    const again = (revision: number) =>
      rerender(<FilterSteps slug="demo" person="dana" status={status("filter.fulltext", "drafting")} revision={revision} onChanged={() => {}} />);
    again(1);
    expect(await screen.findByRole("alert")).toHaveTextContent("the database is away");
    expect(rows().length).toBeGreaterThan(0); // still there
    vi.stubGlobal("fetch", good);
    again(2);
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(rows().length).toBeGreaterThan(0);
  });

  it("closes the link form once the reports are linked", async () => {
    const linked = REPORTS.map((r) => (r.paper === "p-c" || r.paper === "p-d" ? { ...r, study: "p-d" } : r));
    server(REPORTS, COUNTS, undefined, linked);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(screen.getByRole("region", { name: "Study" })).toHaveTextContent("One of 2 reports"));
    expect(screen.queryByRole("button", { name: "Link the reports" })).not.toBeInTheDocument();
  });

  it("checks this report as primary when the chosen primary is unticked", async () => {
    const calls = server();
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" }));
    const primary = screen.getByRole("group", { name: "Primary report" });
    await userEvent.click(within(primary).getByRole("radio", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    expect(within(primary).getByRole("radio", { name: "Preprint version" })).toBeChecked();
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-a"], primary: "p-c" });
  });

  const TRIO = [REPORTS[0], REPORTS[1], { ...REPORTS[2], study: "p-d" }, { ...REPORTS[3], study: "p-d" }].map((r) =>
    r.paper === "p-a" ? { ...r, study: "p-d" } : r,
  ); // p-a, p-c and p-d are one study

  it("takes an unticked report out of the study before linking the rest (#772)", async () => {
    const calls = server(TRIO);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    expect(screen.getByText(/Untick a report to take it out of this study/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" })); // unticked
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    const order = calls.filter((c) => c.method === "POST").map((c) => c.path.replace("/projects/demo/fulltext/", ""));
    expect(order).toEqual(["studies/unlink", "studies"]);
    expect(posted(calls, "/studies/unlink")[0].body).toEqual({ by: "dana", reports: ["p-a"] });
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-d"] });
  });

  it("takes this report out of its study when every other one is unticked (#772)", async () => {
    const calls = server(TRIO);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("button", { name: "Take this report out of the study" }));
    await waitFor(() => expect(posted(calls, "/studies/unlink")).toHaveLength(1));
    expect(posted(calls, "/studies/unlink")[0].body).toEqual({ by: "dana", reports: ["p-c"] }); // the others stay linked
    expect(posted(calls, "/fulltext/studies")).toHaveLength(0);
  });

  it("moves this report to another study without separating the ones it leaves (#795)", async () => {
    const calls = server(TRIO);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" })); // unticked
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" })); // unticked
    await userEvent.click(screen.getByRole("checkbox", { name: "Waiting report" })); // ticked: the new study
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    // this report alone is taken out, so p-a and p-d stay one study; then it is linked with p-b
    expect(posted(calls, "/studies/unlink")[0].body).toEqual({ by: "dana", reports: ["p-c"] });
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-b"] });
    expect(await screen.findByText("Took this report out of its study. Linked 2 reports as one study.")).toBeInTheDocument();
  });

  it("reads the studies again when the unlink went through and the link was refused (#795)", async () => {
    const after = TRIO.map((r) => (r.paper === "p-a" ? { ...r, study: "p-a" } : r)); // p-a was taken out
    const calls = server(TRIO, COUNTS, undefined, after);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let refuse = true;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/fulltext/studies") && refuse) {
        refuse = false;
        return new Response(JSON.stringify({ detail: "this link would take another report out" }), { status: 422 });
      }
      return base(url, init);
    });
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" }));
    const reads = () => calls.filter((c) => c.method === "GET" && c.path === "/projects/demo/fulltext").length;
    const before = reads();
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("would take another report out");
    // the page read the reports again: p-a is no longer in this study, so a retry only links
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    if (!screen.queryByRole("button", { name: "Link the reports" })) {
      await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    }
    await userEvent.click(screen.getByRole("checkbox", { name: "Waiting report" })); // the corrected retry
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    // the refused link answered before the test server saw it; the retry reaches it, and p-a is
    // not taken out a second time, which the server would refuse as "not linked to another report"
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-d", "p-b"] });
    expect(posted(calls, "/studies/unlink")).toHaveLength(1);
  });

  it("offers a linked report that is not at full text, so a new link can keep it (#853)", async () => {
    // p-c is linked with p-a, which the page does not list (excluded at title and abstract)
    const reports = [REPORTS[1], { ...REPORTS[2], study_reports: ["p-c", "p-a"] }, REPORTS[3]];
    const calls = server(reports);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    expect(screen.getByText(/One of 2 reports of one study/)).toBeInTheDocument(); // not "a study of its own"
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    const kept = screen.getByRole("checkbox", { name: /Agent excluded \(not at full text\)/ });
    expect(kept).toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: "Journal version" }));
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-a", "p-d"] });
    expect(posted(calls, "/studies/unlink")).toHaveLength(0); // nothing to take out: the link keeps p-a
  });

  it("offers the unlisted report of a study this form ticks, from another report's panel (#853)", async () => {
    // p-c is linked with p-a (not at full text); the person opens p-d and ticks p-c
    const reports = [REPORTS[1], { ...REPORTS[2], study_reports: ["p-c", "p-a"] }, REPORTS[3]];
    const calls = server(reports);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Journal version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    expect(screen.queryByRole("checkbox", { name: /Agent excluded/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: "Preprint version" }));
    const offered = screen.getByRole("checkbox", { name: /Agent excluded \(not at full text\)/ });
    expect(offered).not.toBeChecked();
    await userEvent.click(offered);
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-d", "p-c", "p-a"] });
  });

  it("offers Link to study for the only report at full text when it is linked to others (#853)", async () => {
    server([{ ...REPORTS[2], study_reports: ["p-c", "p-a"] }]);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    expect(screen.getByRole("checkbox", { name: /Agent excluded \(not at full text\)/ })).toBeChecked();
  });

  it("takes out a linked report that is not at full text when it is unticked (#853)", async () => {
    const reports = [REPORTS[1], { ...REPORTS[2], study_reports: ["p-c", "p-a", "p-d"], study: "p-c" }, { ...REPORTS[3], study: "p-c", study_reports: ["p-c", "p-a", "p-d"] }];
    const calls = server(reports);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Agent excluded \(not at full text\)/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    await waitFor(() => expect(posted(calls, "/fulltext/studies")).toHaveLength(1));
    expect(posted(calls, "/studies/unlink")[0].body).toEqual({ by: "dana", reports: ["p-a"] });
    expect(posted(calls, "/fulltext/studies")[0].body).toMatchObject({ reports: ["p-c", "p-d"] });
  });

  it("shows the server's refusal of a link that would separate linked reports (#772)", async () => {
    server();
    const base = vi.mocked(fetch).getMockImplementation()!;
    const refusal = 'this link would take "Journal version" (p-d) out of the study they are linked in: add them to the link, or unlink them first';
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url).endsWith("/fulltext/studies") ? new Response(JSON.stringify({ detail: refusal }), { status: 422 }) : base(url, init),
    );
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Agent excluded" }));
    await userEvent.click(screen.getByRole("button", { name: "Link the reports" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("add them to the link, or unlink them first");
  });

  it("keeps the form and shows the reason when marking is refused", async () => {
    server();
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url).endsWith("/fulltext/retrievals")
        ? new Response(JSON.stringify({ detail: "p-b was excluded at title and abstract" }), { status: 422 })
        : base(url, init),
    );
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Waiting report/ }));
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Why it could not be retrieved" }), "no access");
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("p-b was excluded at title and abstract");
    expect(screen.getByRole("textbox", { name: "Why it could not be retrieved" })).toHaveValue("no access");
  });

  it("offers no link that would change nothing, and Cancel clears the retrieval reason", async () => {
    server([
      { ...REPORTS[2], study: "p-d" },
      { ...REPORTS[3], study: "p-d" },
    ]);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    await userEvent.click(screen.getByRole("button", { name: "Link to study" }));
    expect(screen.getByRole("button", { name: "Link the reports" })).toBeDisabled(); // already linked, same primary
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Why it could not be retrieved" }), "no access");
    await userEvent.click(within(screen.getByRole("region", { name: "Retrieval" })).getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Mark not retrieved" }));
    expect(screen.getByRole("textbox", { name: "Why it could not be retrieved" })).toHaveValue("");
  });

  it("says which study a linked report belongs to", async () => {
    server([
      { ...REPORTS[2], study: "p-d" },
      { ...REPORTS[3], study: "p-d" },
    ]);
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Preprint version/ }));
    expect(screen.getByRole("region", { name: "Study" })).toHaveTextContent(
      "One of 2 reports of one study, counted once. Primary report: Journal version.",
    );
    expect(screen.getAllByText("Linked report").length).toBeGreaterThan(0);
  });

  it("lists what blocks approval while it awaits review", async () => {
    server();
    page("filter.fulltext", "awaiting_review");
    const box = await screen.findByRole("region", { name: "Before you approve" });
    expect(box).toHaveTextContent("1 report waits for the PDF");
    expect(box).toHaveTextContent("3 reports need your decision");
  });
});

describe("full-text rows", () => {
  const person = (paper_id: string, decision: string) => ({ ...agent(paper_id, decision), by: "dana" }) as never;

  it("treats the other reports of a study a person included as settled", () => {
    const reports: FulltextReport[] = [
      { paper: "p-c", retrieval: "retrieved", study: "p-d", agent: null, final: null },
      { paper: "p-d", retrieval: "retrieved", study: "p-d", agent: null, final: { decision: person("p-d", "include"), source: "person" } },
      { paper: "p-a", retrieval: "not_retrieved", study: "p-a", agent: null, final: null },
      { paper: "p-b", retrieval: "retrieved", study: "p-b", agent: null, final: { decision: person("p-b", "unsure"), source: "person" } },
    ];
    const rows = fulltextRows(reports, LIBRARY);
    const by = (id: string) => rows.find((r) => r.paper.id === id)!;
    expect(by("p-c").needsYou).toBe(false);
    expect(by("p-c").linked).toEqual(["p-d"]);
    expect(by("p-d").primary).toBe(true);
    expect(by("p-a").needsYou).toBe(false); // not retrieved: never assessed
    expect(by("p-a").final).toBeNull();
    expect(by("p-b").needsYou).toBe(true); // unsure does not settle a report
    expect(fulltextBlockers(rows)).toEqual(["1 report needs your decision (include or exclude)"]);
  });
});
