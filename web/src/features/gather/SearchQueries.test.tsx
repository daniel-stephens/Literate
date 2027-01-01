import { CanWrite, Held, OWN_MODEL_NEEDED, Refused, RunHeld } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectStatus, QueryHelp } from "../../api";
import GatherPage from "./GatherPage";
import { movedEdits, NO_EDITS } from "./PlanView";
import SearchQueries from "./SearchQueries";

const HELP: QueryHelp = {
  databases: [
    { id: "scopus", label: "Scopus", syntax: "AND, OR and AND NOT.", fields: ["TITLE-ABS-KEY(…)"], export: "Export as RIS." },
    { id: "google_scholar", label: "Google Scholar", syntax: "Keep it short.", fields: ["intitle:word"], export: "No bulk export: upload the PDFs." },
  ],
  plan: null,
  not_run_here: "No query is run here.",
  can_write: true,
};
const QUERY = 'TITLE-ABS-KEY("large language model*")';
const WITH_PLAN: QueryHelp = {
  ...HELP,
  plan: {
    version: 1,
    plan: {
      protocol_version: 1,
      concepts: [{ name: "Models", terms: ["LLM", "large language model"] }],
      queries: [{ database: "scopus", query: QUERY, rationale: "One block." }],
      notes: null,
      perspectives: [{ kind: "field", name: "Library science", why: "They say reading aids.", terms: [] }],
      databases: ["scopus"],
      by: "query-agent",
    },
  },
};

type Call = { method: string; path: string; body: unknown };

function server(routes: Record<string, () => { code?: number; data: unknown }>) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const found = routes[`${method} ${path}`]?.() ?? { code: 404, data: { detail: `no ${path}` } };
      return new Response(JSON.stringify(found.data), { status: found.code ?? 200 });
    }),
  );
  return calls;
}
const GET = "GET /projects/demo/query-help";
const RUN = "POST /projects/demo/query-help/run";
const JOB = "GET /projects/demo/jobs/job-q";

afterEach(() => vi.unstubAllGlobals());

const show = (props: Partial<Parameters<typeof SearchQueries>[0]> = {}) =>
  render(<SearchQueries slug="demo" person="dana" checkpoint="gather.upload" onChanged={() => {}} {...props} />);
const panel = () => screen.findByRole("region", { name: "Search queries" });

describe("SearchQueries (#958)", () => {
  it("drafts for the picked databases, once, then shows the queries", async () => {
    let done = false;
    const calls = server({
      [GET]: () => ({ data: done ? WITH_PLAN : HELP }),
      [RUN]: () => ({ code: 202, data: { job_id: "job-q" } }),
      [JOB]: () => {
        done = true;
        return { data: { job_id: "job-q", state: "done", result: { ok: true } } };
      },
    });
    const onChanged = vi.fn();
    show({ onChanged });
    const region = await panel();
    const draft = within(region).getByRole("button", { name: "Draft the queries" });
    expect(draft).toBeDisabled();
    expect(region).toHaveTextContent("Pick at least one database.");
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    await userEvent.type(within(region).getByRole("textbox"), " English only ");
    await userEvent.dblClick(draft);
    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([{ databases: ["scopus"], request: "English only" }]);
    expect(onChanged).toHaveBeenCalled(); // so the rest of the page knows a job is running
    expect(await within(region).findByText(QUERY, undefined, { timeout: 3000 })).toBeInTheDocument();
    expect(region).toHaveTextContent("No query is run here.");
    expect(region).toHaveTextContent("Models: LLM · large language model");
    expect(region).toHaveTextContent("Library science");
    expect(region).toHaveTextContent("Getting the results out: Export as RIS.");
    // the saved picks are the start of a revision
    expect(within(region).getByRole("checkbox", { name: "Scopus", hidden: true })).toBeChecked();
    expect(within(region).getByRole("checkbox", { name: "Google Scholar", hidden: true })).not.toBeChecked();
  });

  it("keeps what was asked for when the run fails, and says why", async () => {
    server({
      [GET]: () => ({ data: HELP }),
      [RUN]: () => ({ code: 202, data: { job_id: "job-q" } }),
      [JOB]: () => ({ data: { job_id: "job-q", state: "failed", error: "the budget is spent" } }),
    });
    show();
    const region = await panel();
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    await userEvent.type(within(region).getByRole("textbox"), "English only");
    await userEvent.click(within(region).getByRole("button", { name: "Draft the queries" }));
    expect(await within(region).findByRole("alert", undefined, { timeout: 3000 })).toHaveTextContent("the budget is spent");
    expect(within(region).getByRole("checkbox", { name: "Scopus" })).toBeChecked();
    expect(within(region).getByRole("textbox")).toHaveValue("English only");
  });

  it("copies a query, and says so when the browser refuses", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }) });
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    show();
    const copy = within(await panel()).getByRole("button", { name: "Copy the Scopus query" });
    await user.click(copy);
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    expect(write).toHaveBeenCalledWith(QUERY);
    write.mockRejectedValue(new Error("not allowed"));
    await user.click(copy);
    expect(await screen.findByText(/Select the query and copy it yourself/)).toBeInTheDocument();
  });

  it("waits while a job runs, and reads the plan again when it ends", async () => {
    let data = HELP;
    const calls = server({ [GET]: () => ({ data }) });
    const at = (held: string | null) => (
      <Held.Provider value={held}>
        <SearchQueries slug="demo" person="dana" checkpoint="gather.upload" onChanged={() => {}} />
      </Held.Provider>
    );
    const { rerender } = render(at("The agent is still working on this review."));
    const region = await panel();
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    expect(within(region).getByRole("button", { name: "Draft the queries" })).toBeDisabled();
    expect(region).toHaveTextContent("You can ask for queries once it has finished.");
    data = WITH_PLAN;
    rerender(at(null));
    expect(await within(region).findByText(QUERY)).toBeInTheDocument();
    expect(calls).toHaveLength(2);
  });

  it("says a model connection is needed first, and only the draft waits for it (#995)", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }) });
    const onImport = vi.fn();
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <SearchQueries slug="demo" person="dana" checkpoint="gather.upload" onChanged={() => {}} onImport={onImport} />
      </RunHeld.Provider>,
    );
    const help = await panel();
    await userEvent.click(within(help).getByText("Change the databases or ask for a revision"));
    expect(within(help).getByRole("button", { name: "Revise the queries" })).toBeDisabled();
    expect(within(help).getByText(OWN_MODEL_NEEDED)).toBeInTheDocument();
    await userEvent.click(within(help).getByRole("button", { name: /^Import results/ }));
    expect(onImport).toHaveBeenCalledTimes(1);
  });

  it("past Upload shows a saved plan to read, and nothing when there is none", async () => {
    const calls = server({ [GET]: () => ({ data: { ...HELP, can_write: false } }) });
    const none = show();
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(screen.queryByRole("region", { name: "Search queries" })).toBeNull();
    none.unmount();
    server({ [GET]: () => ({ data: { ...WITH_PLAN, can_write: false } }) });
    show();
    const region = await panel();
    expect(within(region).getByRole("button", { name: "Copy the Scopus query" })).toBeInTheDocument();
    expect(within(region).queryByRole("checkbox", { hidden: true })).toBeNull();
    expect(within(region).queryByRole("button", { name: /Import results/ })).toBeNull();
  });

  it("follows a run it did not start, says why it failed, and keeps what is typed here", async () => {
    let state = "running";
    server({
      [GET]: () => ({ data: HELP }),
      [JOB]: () => ({ data: state === "running" ? { job_id: "job-q", state } : { job_id: "job-q", state, error: "the budget is spent" } }),
    });
    const at = (drafting: string | null) => (
      <SearchQueries slug="demo" person="dana" checkpoint="gather.upload" drafting={drafting} onChanged={() => {}} />
    );
    const { rerender } = render(at(null));
    const region = await panel();
    await userEvent.type(within(region).getByRole("textbox"), "English only");
    rerender(at("job-q"));
    expect(within(region).getByText(/The agent is writing a query/)).toBeInTheDocument();
    state = "failed";
    rerender(at(null)); // the status can say the run is over before this page has asked how it went
    expect(await within(region).findByRole("alert", undefined, { timeout: 3000 })).toHaveTextContent("the budget is spent");
    expect(within(region).getByRole("textbox")).toHaveValue("English only");
  });

  it("says why the last draft failed after the page was closed, and not while a new one runs (#1003)", async () => {
    server({
      [GET]: () => ({ data: { ...WITH_PLAN, last_failure: "max_turns: the model gave no answer" } }),
      [RUN]: () => ({ code: 202, data: { job_id: "job-q" } }),
      [JOB]: () => ({ data: { job_id: "job-q", state: "running" } }),
    });
    show();
    const region = await panel();
    // opened after the draft ended: the server's reason, said to be the draft's, with the last plan
    expect(await within(region).findByRole("alert")).toHaveTextContent("The last draft failed: max_turns: the model gave no answer");
    expect(within(region).getByText(QUERY)).toBeInTheDocument();
    // a new draft (Scopus is picked from the plan): the old reason goes at once, although the
    // server, which has not started the job yet, still sends it
    expect(within(region).getByRole("checkbox", { name: "Scopus" })).toBeChecked();
    await userEvent.click(within(region).getByRole("button", { name: "Revise the queries" }));
    expect(await within(region).findByText(/The agent is writing a query/)).toBeInTheDocument();
    expect(within(region).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows nothing for an older server without the field, or a draft that went well (#1003)", async () => {
    for (const help of [WITH_PLAN, { ...WITH_PLAN, last_failure: null }]) {
      server({ [GET]: () => ({ data: help }) });
      const { unmount } = show();
      const region = await panel();
      expect(await within(region).findByText(QUERY)).toBeInTheDocument();
      expect(within(region).queryByRole("alert")).not.toBeInTheDocument();
      unmount();
    }
  });

  it("does not show the old failure after a new draft went well, while the plan is read again (#1014 R1-1)", async () => {
    let state = "running";
    server({
      [GET]: () => ({ data: { ...WITH_PLAN, last_failure: "max_turns: no answer" } }),
      [RUN]: () => ({ code: 202, data: { job_id: "job-q" } }),
      [JOB]: () => ({ data: state === "running" ? { job_id: "job-q", state } : { job_id: "job-q", state, result: { ok: true } } }),
    });
    // the first read carries the old failure; the read after the run is still on its way
    const real = fetch;
    let gets = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const read = url.endsWith("/query-help") && (init?.method ?? "GET") === "GET";
        if (read && ++gets > 1) return new Promise<Response>(() => {});
        return real(url, init);
      }),
    );
    show();
    const region = await panel();
    expect(await within(region).findByRole("alert")).toHaveTextContent("The last draft failed: max_turns: no answer");
    await userEvent.click(within(region).getByRole("button", { name: "Revise the queries" }));
    expect(await within(region).findByText(/The agent is writing a query/)).toBeInTheDocument();
    state = "done";
    await waitFor(() => expect(within(region).queryByText(/The agent is writing a query/)).not.toBeInTheDocument(), { timeout: 3000 });
    expect(within(region).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("has the status read again when a draft is refused", async () => {
    server({ [GET]: () => ({ data: HELP }), [RUN]: () => ({ code: 409, data: { detail: "a job is running" } }) });
    const refused = vi.fn();
    render(
      <Refused.Provider value={refused}>
        <SearchQueries slug="demo" person="dana" checkpoint="gather.upload" onChanged={() => {}} />
      </Refused.Provider>,
    );
    const region = await panel();
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    await userEvent.click(within(region).getByRole("button", { name: "Draft the queries" }));
    expect(await within(region).findByRole("alert")).toHaveTextContent("a job is running");
    expect(refused).toHaveBeenCalledTimes(1);
  });

  it("offers a read-only member no draft", async () => {
    server({ [GET]: () => ({ data: HELP }) });
    render(
      <CanWrite.Provider value={false}>
        <SearchQueries slug="demo" person="rita" checkpoint="gather.upload" onChanged={() => {}} />
      </CanWrite.Provider>,
    );
    const region = await panel();
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    expect(within(region).getByRole("button", { name: "Draft the queries" })).toBeDisabled();
  });
});

describe("editing the queries by hand (#1004)", () => {
  const PUT = "PUT /projects/demo/query-help";
  const V1 = WITH_PLAN.plan!;
  const query = (database: string, text: string) => ({ database, query: text, rationale: null });
  const version = (n: number, queries: ReturnType<typeof query>[], more: Partial<typeof V1.plan> = {}): QueryHelp => ({
    ...HELP,
    plan: { version: n, plan: { ...V1.plan, queries, ...more } },
  });
  // unsaved edits outlive the page, so each test is another person's
  let n = 0;
  const as = (props: Partial<Parameters<typeof SearchQueries>[0]> = {}) => show({ person: `p${n}`, ...props });
  beforeEach(() => {
    n += 1;
  });
  const click = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
  const type = async (name: string, text: string) => {
    const box = screen.getByRole("textbox", { name });
    await userEvent.clear(box);
    await userEvent.type(box, text);
  };

  it("saves changed, added and removed queries and keywords at once, on the version they were made on", async () => {
    const two = version(3, [query("scopus", "a"), query("google_scholar", "b")]);
    const after = version(4, [query("scopus", "a2"), query("google_scholar", "c")]);
    const put = vi.fn(() => ({ data: after.plan }));
    let reads = 0;
    const calls = server({ [GET]: () => ({ data: (reads += 1) === 1 ? two : after }), [PUT]: put });
    as();
    await click("Edit the Scopus query");
    expect(screen.queryByRole("button", { name: "Copy the Scopus query" })).toBeNull(); // it would copy the saved text
    await type("Scopus query", "a2");
    await click("Remove the Google Scholar query");
    await click("Add a query of your own");
    await userEvent.selectOptions(screen.getByLabelText("Database of your query 1"), "Google Scholar");
    await type("Your query 1", "c");
    await click("Edit the keywords");
    await type("Keywords of concept 1", "LLM");
    expect(screen.queryByText(/check|runs once/i)).toBeNull();
    await click("Save the changes");
    expect(await screen.findByText("a2")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the changes" })).toBeNull();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      by: `p${n}`,
      base_version: 3,
      queries: [
        { database: "scopus", query: "a2", was: "a" },
        { database: "google_scholar", query: "c", add: true },
      ],
      remove: [{ database: "google_scholar", query: "b" }],
      concepts: [{ name: "Models", terms: ["LLM"] }],
    });
    expect(put).toHaveBeenCalledTimes(1);
  });

  it("keeps the edits when someone saved first, and moves them onto the newer version", async () => {
    let data = version(1, [query("scopus", "a"), query("scopus", "b")]);
    const calls = server({
      [GET]: () => ({ data }),
      [PUT]: () => (data.plan?.version === 1 ? { code: 200, data: {} } : { code: 409, data: { detail: "the plan was changed since v1" } }),
    });
    as();
    await click("Edit the Scopus query");
    await type("Scopus query", "mine a");
    await click("Edit the Scopus query 2");
    await type("Scopus query 2", "mine b");
    data = version(2, [query("scopus", "new"), query("scopus", "b")], { by: "lee" });
    await click("Save the changes");
    expect(await screen.findByText(/Version 2 of the queries was saved while you were editing version 1 \(by lee\)/)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Scopus query" })).toHaveValue("mine a");
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeDisabled();
    await click("Move my changes to version 2");
    expect(screen.getByText("new")).toBeInTheDocument(); // lee's query stays, and mine is beside it
    expect(screen.getByRole("textbox", { name: "Your query 1" })).toHaveValue("mine a");
    expect(screen.getByRole("textbox", { name: "Scopus query 2" })).toHaveValue("mine b");
    await click("Save the changes");
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2));
    expect(calls.filter((c) => c.method === "PUT")[1].body).toMatchObject({
      base_version: 2,
      queries: [
        { database: "scopus", query: "mine b", was: "b" },
        { database: "scopus", query: "mine a", add: true },
      ],
    });
  });

  it("keeps the edits when a save fails, and when the person leaves and comes back", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }), [PUT]: () => ({ code: 422, data: { detail: "the query is too long" } }) });
    const first = as();
    await click("Edit the Scopus query");
    await type("Scopus query", "mine");
    await click("Save the changes");
    expect(await screen.findByRole("alert")).toHaveTextContent("the query is too long");
    expect(screen.getByRole("textbox", { name: "Scopus query" })).toHaveValue("mine");
    first.unmount();
    as();
    expect(await screen.findByRole("textbox", { name: "Scopus query" })).toHaveValue("mine");
    await click("Save the changes");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await click("Cancel");
    expect(screen.getByText(QUERY)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("lets nothing be changed or cancelled while a save is on its way (#1008)", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }) });
    const answers = fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => (init?.method === "PUT" ? new Promise(() => {}) : answers(url, init)));
    as();
    await click("Edit the keywords");
    await type("Concept 1", "Language models");
    await click("Add a query of your own");
    await type("Your query 1", "mine");
    await click("Save the changes");
    expect(await screen.findByText("Saving…")).toBeInTheDocument();
    for (const name of ["Cancel", "Add a concept", "Drop your query 1", "Add a query of your own", "Edit the Scopus query"])
      expect(screen.getByRole("button", { name })).toBeDisabled();
    for (const name of ["Concept 1", "Your query 1"]) expect(screen.getByRole("textbox", { name })).toBeDisabled();
    expect(screen.getByLabelText("Database of your query 1")).toBeDisabled();
  });

  it("says when keywords would be replaced, and when a removed query stays because it was changed (#1008)", async () => {
    let data = version(1, [query("scopus", "a"), query("google_scholar", "b")]);
    server({ [GET]: () => ({ data }), [PUT]: () => ({ code: 409, data: { detail: "changed since v1" } }) });
    as();
    await click("Remove the Scopus query");
    await click("Edit the keywords");
    await type("Keywords of concept 1", "mine");
    data = version(2, [query("scopus", "a2"), query("google_scholar", "b")], { concepts: [{ name: "Models", terms: ["theirs"] }] });
    await click("Save the changes");
    expect(await screen.findByText(/It has other keywords too: saving yours replaces them/)).toBeInTheDocument();
    await click("Move my changes to version 2");
    expect(screen.getByText(/You removed a query for Scopus that was changed in the meantime, so it is still here/)).toBeInTheDocument();
    expect(screen.getByText("a2")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Keywords of concept 1" })).toHaveValue("mine");
    await click("Remove the Scopus query"); // done as it says: it is not asked again
    expect(screen.queryByText(/changed in the meantime/)).toBeNull();
  });

  it("lets the person dismiss the note when the removal was their only edit (#1008)", async () => {
    let data = version(1, [query("scopus", "a"), query("google_scholar", "b")]);
    server({ [GET]: () => ({ data }), [PUT]: () => ({ code: 409, data: { detail: "changed since v1" } }) });
    as();
    await click("Remove the Scopus query");
    data = version(2, [query("scopus", "a2"), query("google_scholar", "b")]);
    await click("Save the changes");
    await click("Move my changes to version 2");
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(screen.getByText(/changed in the meantime/)).toBeInTheDocument();
    await click("Dismiss");
    expect(screen.queryByText(/changed in the meantime/)).toBeNull();
  });

  it("moves removals and additions, and drops what was opened and not changed (#1008)", () => {
    const from = version(1, [query("scopus", "a"), query("pubmed", "b"), query("arxiv", "c")]).plan!.plan;
    const to = version(2, [query("arxiv", "c"), query("pubmed", "b"), query("ieee", "z")]).plan!.plan;
    const mine = { database: "pubmed", query: "new" };
    const concepts = from.concepts.map((c) => ({ name: c.name, terms: c.terms.join("\n") }));
    expect(movedEdits({ drafts: { 1: "b" }, removed: [0, 2], added: [mine], concepts }, from, to)).toEqual({
      draft: { ...NO_EDITS, removed: [0], added: [mine] },
      kept: [], // the Scopus query is gone in the newer version too
    });
  });

  it("makes saving wait for a job, and a draft wait for the edits", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }) });
    const at = (held: string | null) => (
      <Held.Provider value={held}>
        <SearchQueries slug="demo" person={`p${n}`} checkpoint="gather.upload" onChanged={() => {}} />
      </Held.Provider>
    );
    const { rerender } = render(at(null));
    await click("Edit the Scopus query");
    await type("Scopus query", "mine");
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeEnabled();
    await userEvent.click(screen.getByText("Change the databases or ask for a revision"));
    expect(screen.getByRole("button", { name: "Revise the queries" })).toBeDisabled();
    expect(screen.getByText("Save or cancel your changes to the queries first.")).toBeInTheDocument();
    rerender(at("The agent is still working on this review."));
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeDisabled();
    expect(screen.getByText(/You can save once it has finished/)).toBeInTheDocument();
  });

  it("keeps the edits, unsaved, when the review moves on from Upload", async () => {
    let can = true;
    server({ [GET]: () => ({ data: { ...WITH_PLAN, can_write: can } }) });
    const at = (checkpoint: string) => <SearchQueries slug="demo" person={`p${n}`} checkpoint={checkpoint} onChanged={() => {}} />;
    const { rerender } = render(at("gather.upload"));
    await click("Edit the Scopus query");
    await type("Scopus query", "mine");
    can = false;
    rerender(at("filter"));
    expect(await screen.findByText(/The review has moved on from Upload/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeDisabled();
    await click("Cancel");
    expect(screen.queryByRole("button", { name: "Edit the Scopus query" })).toBeNull();
  });

  it("offers a read-only member no edit", async () => {
    server({ [GET]: () => ({ data: WITH_PLAN }) });
    render(
      <CanWrite.Provider value={false}>
        <SearchQueries slug="demo" person="rita" checkpoint="gather.upload" onChanged={() => {}} />
      </CanWrite.Provider>,
    );
    expect(await screen.findByRole("button", { name: "Edit the Scopus query" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add a query of your own" })).toBeDisabled();
  });
});

describe("Search queries on the Gather page", () => {
  const STATUS = { slug: "demo", checkpoint: "gather.upload", status: "awaiting_review", papers: 3, done: false, search: false } as unknown as ProjectStatus;
  const page = (held: string | null = null, checkpoint = "gather.upload") => (
    <Held.Provider value={held}>
      <GatherPage slug="demo" person="dana" status={{ ...STATUS, checkpoint } as ProjectStatus} onChanged={() => {}} onWentBack={() => {}} />
    </Held.Provider>
  );
  const routes = {
    [GET]: () => ({ data: WITH_PLAN }),
    "GET /projects/demo/imports": () => ({ data: { imports: [], missing: [] } }),
    "GET /projects/demo/papers": () => ({ data: { papers: [] } }),
  };

  it("offers the form after a go back to Upload, and takes it away when the library is approved (#963)", async () => {
    let at = "filter";
    const calls = server({ ...routes, [GET]: () => ({ data: { ...HELP, can_write: at === "gather.upload" } }) });
    const { rerender } = render(page(null, at));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/query-help"))).toBe(true));
    expect(screen.queryByRole("region", { name: "Search queries" })).toBeNull();
    at = "gather.upload";
    rerender(page(null, at));
    expect(await screen.findByRole("button", { name: "Draft the queries" })).toBeInTheDocument();
    at = "filter";
    rerender(page(null, at));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Search queries" })).toBeNull());
  });

  it("takes a query to the import form", async () => {
    server(routes);
    render(page());
    await userEvent.click(await screen.findByRole("button", { name: "Import results of the Scopus query" }));
    const form = screen.getByRole("form", { name: "Import a database export" });
    expect(within(form).getByLabelText("Source")).toHaveValue("Scopus");
    expect(within(form).getByLabelText("Query, exactly as run")).toHaveValue(QUERY);
    expect(within(form).getByLabelText("Export file")).toHaveFocus();
  });

  it("holds the approval and the import while a job runs, and says why; a plan alone holds nothing", async () => {
    server(routes);
    const { rerender } = render(page("The agent is still working on this review."));
    const next = screen.getByRole("button", { name: /Next: screen the papers/ });
    expect(next).toBeDisabled();
    expect(screen.getByText(/You can go on once it has finished/)).toBeInTheDocument();
    expect(screen.getByText(/You can import once it has finished/)).toBeInTheDocument();
    rerender(page());
    expect(await screen.findByText(QUERY)).toBeInTheDocument();
    expect(next).toBeEnabled();
  });
});

describe("recording what each query returned (#1047)", () => {
  const PUT = "PUT /projects/demo/query-help";
  const ran = (retrieved: number | null, searched_on: string | null = null): QueryHelp => ({
    ...WITH_PLAN,
    plan: {
      version: retrieved === null ? 1 : 2,
      plan: {
        ...WITH_PLAN.plan!.plan,
        queries: [{ database: "scopus", query: QUERY, rationale: "One block.", retrieved, searched_on, recorded_by: retrieved === null ? null : "dana" }],
      },
    },
  });

  it("records the records a query retrieved and the date, saved at once on the latest version", async () => {
    let reads = 0;
    const calls = server({ [GET]: () => ({ data: (reads += 1) === 1 ? ran(null) : ran(340, "2027-01-02") }), [PUT]: () => ({ data: ran(340, "2027-01-02").plan }) });
    show();
    const count = await screen.findByRole("spinbutton", { name: "Records retrieved by the Scopus query" });
    expect(screen.getByRole("button", { name: "Record" })).toBeDisabled(); // nothing typed yet
    await userEvent.type(count, "340");
    const date = screen.getByLabelText("Date the Scopus query was run");
    await userEvent.clear(date);
    await userEvent.type(date, "2027-01-02");
    await userEvent.click(screen.getByRole("button", { name: "Record" }));
    expect(await screen.findByText(/retrieved on 2027-01-02, recorded by dana/)).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      by: "dana",
      base_version: 1,
      queries: [],
      remove: [],
      results: [{ database: "scopus", query: QUERY, retrieved: 340, searched_on: "2027-01-02" }],
    });
    expect(await screen.findByText(/Records retrieved in all:/)).toHaveTextContent("Records retrieved in all: 340 from 1 database.");
  });

  it("refuses a count that is not a whole number, and past Upload only shows what was recorded", async () => {
    server({ [GET]: () => ({ data: ran(null) }) });
    const { unmount } = show();
    await userEvent.type(await screen.findByRole("spinbutton", { name: "Records retrieved by the Scopus query" }), "2.5");
    expect(screen.getByText("A whole number, 0 or more.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Record" })).toBeDisabled();
    unmount();
    vi.unstubAllGlobals();
    server({ [GET]: () => ({ data: { ...ran(120, "2027-01-03"), can_write: false } }) });
    show({ checkpoint: "filter" });
    expect(await screen.findByText(/retrieved on 2027-01-03/)).toBeInTheDocument();
    expect(screen.queryByRole("spinbutton")).toBeNull();
  });

  it("shows a result someone else recorded instead of offering to clear it (#1048 R1-6)", async () => {
    let reads = 0;
    const calls = server({ [GET]: () => ({ data: (reads += 1) === 1 ? ran(null) : ran(340, "2027-01-02") }) });
    const { rerender } = show();
    await screen.findByRole("spinbutton", { name: "Records retrieved by the Scopus query" });
    // the same panel reads the plan again (its revision moves), as after another person's save
    rerender(<SearchQueries slug="demo" person="dana" checkpoint="gather.upload " onChanged={() => {}} />);
    await waitFor(() => expect(screen.getByRole("spinbutton", { name: "Records retrieved by the Scopus query" })).toHaveValue(340));
    expect(screen.queryByRole("button", { name: "Clear" })).toBeNull();
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("warns that changing a query with a result clears it (#1048 R1-4)", async () => {
    server({ [GET]: () => ({ data: ran(340, "2027-01-02") }) });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Edit the Scopus query" }));
    const box = screen.getByRole("textbox", { name: "Scopus query" });
    expect(screen.queryByText(/saving clears that/)).toBeNull(); // not changed yet
    await userEvent.type(box, " AND rats");
    expect(screen.getByText(/This query has 340 records retrieved recorded/)).toBeInTheDocument();
  });

  it("warns that removing a query with a result takes that search out (#1051 R2-3)", async () => {
    const two = ran(340, "2027-01-02");
    two.plan!.plan.queries = [...two.plan!.plan.queries, { database: "scopus", query: "TITLE(other)", rationale: "Another." }];
    server({ [GET]: () => ({ data: two }) });
    show({ person: "remover" }); // unsaved edits are kept per person
    await userEvent.click(await screen.findByRole("button", { name: "Edit the Scopus query" }));
    await userEvent.click(screen.getAllByRole("button", { name: /^Remove the / })[0]);
    expect(screen.getByText(/It has 340 records retrieved recorded: removing it takes that search out/)).toBeInTheDocument();
  });

  it("leaves the date empty for a result saved without one, and offers no change to save (#1051 R2-4)", async () => {
    const calls = server({ [GET]: () => ({ data: ran(340) }) });
    show({ person: "undated" }); // unsaved edits are kept per person
    expect(await screen.findByRole("spinbutton", { name: "Records retrieved by the Scopus query" })).toHaveValue(340);
    expect(screen.getByLabelText("Date the Scopus query was run")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Update" })).toBeDisabled(); // nothing to save: no date is made up
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });
});
