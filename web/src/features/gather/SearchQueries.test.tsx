import { CanWrite, Held, OWN_MODEL_NEEDED, RunHeld } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ProjectStatus, QueryHelp } from "../../api";
import GatherPage from "./GatherPage";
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
      queries: [{ database: "scopus", query: QUERY, rationale: "One block.", check: null }],
      notes: null,
      perspectives: [{ kind: "field", name: "Library science", why: "They say reading aids.", terms: [] }],
      seeds: [],
      recall: null,
      missed_seeds: [],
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
  render(<SearchQueries slug="demo" person="dana" onChanged={() => {}} {...props} />);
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
        <SearchQueries slug="demo" person="dana" onChanged={() => {}} />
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
        <SearchQueries slug="demo" person="dana" onChanged={() => {}} onImport={onImport} />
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

  it("offers a read-only member no draft", async () => {
    server({ [GET]: () => ({ data: HELP }) });
    render(
      <CanWrite.Provider value={false}>
        <SearchQueries slug="demo" person="rita" onChanged={() => {}} />
      </CanWrite.Provider>,
    );
    const region = await panel();
    await userEvent.click(within(region).getByRole("checkbox", { name: "Scopus" }));
    expect(within(region).getByRole("button", { name: "Draft the queries" })).toBeDisabled();
  });
});

describe("Search queries on the Gather page", () => {
  const STATUS = { slug: "demo", checkpoint: "gather.upload", status: "awaiting_review", papers: 3, done: false, search: false } as unknown as ProjectStatus;
  const page = (held: string | null = null) => (
    <Held.Provider value={held}>
      <GatherPage slug="demo" person="dana" status={STATUS} draft={null} onChanged={() => {}} onConfigure={() => {}} onWentBack={() => {}} />
    </Held.Provider>
  );
  const routes = {
    [GET]: () => ({ data: WITH_PLAN }),
    "GET /projects/demo/imports": () => ({ data: { imports: [], missing: [] } }),
    "GET /projects/demo/papers": () => ({ data: { papers: [] } }),
  };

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
