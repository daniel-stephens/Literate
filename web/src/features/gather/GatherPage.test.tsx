import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { loadServerConfig } from "../../data/serverConfig";
import { act, cleanup, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { missingPlans } from "./GatherPage";
import StageView from "../../StageView";
import type { ProjectStatus, QueryPlan, SnowballDraft } from "../../api";
import { OWN_MODEL_NEEDED } from "../../access";
import { withoutModelConnection } from "../../runHeld.testing";

function status(checkpoint: string, state: ProjectStatus["status"]): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "scoping",
    settings_bundle: "scoping",
    protocol_version: 1,
    checkpoint,
    status: state,
    done: false,
    papers: 1,
    decisions: 0,
    answers: 0,
    spent_usd: 0,
    send_back_notes: [],
  };
}

const PLAN: QueryPlan = {
  protocol_version: 1,
  concepts: [{ name: "LLM", terms: ["large language model", "LLM"] }],
  queries: [
    {
      database: "openalex",
      query: '"large language model" AND evaluation',
      rationale: "Broad coverage",
      check: { run_id: "s-1", status: "ok", reason: null, total: 5321, returned: 25, found_seeds: ["p-1"], missed_seeds: [] },
    },
    {
      database: "arxiv",
      query: 'all:"large language model"',
      rationale: null,
      check: { run_id: "s-2", status: "skipped", reason: "turned off for this review", total: null, returned: 0, found_seeds: [], missed_seeds: [] },
    },
  ],
  notes: null,
  seeds: ["p-1"],
  recall: 1,
  missed_seeds: [],
};

const SNOWBALL: SnowballDraft = {
  protocol_version: 1,
  lookups: ["r-1", "r-2"],
  lookup_counts: { ok: 1, failed: 1, skipped: 0 },
  lookup_problems: ["semantic_scholar: HTTP 429"],
  candidates: [
    { id: "c-1", title: "Picked paper", year: 2024, doi: null, venue: "ACL", found_by: [{ seed: "p-1", direction: "references", database: "openalex", run_id: "r-1" }], shown: true, abstract: null },
    { id: "c-2", title: "Left out paper", year: 2019, doi: null, venue: null, found_by: [{ seed: "p-1", direction: "citations", database: "openalex", run_id: "r-1" }], shown: true, abstract: null },
  ],
  selected: [{ id: "c-1", reason: "Evaluates LLMs on long documents" }],
  notes: null,
};

const SERVER = {
  runtimes: [],
  default_runtime: "openai",
  runtime_env: "LITERATE_RUNTIME",
  budget_usd: 25,
  budget_env: "LITERATE_BUDGET_USD",
  auto_approve: false,
  connectors: [
    { name: "arxiv", ready: true, reason: null },
    { name: "openalex", ready: true, reason: null },
    { name: "ieee", ready: false, reason: "IEEE_API_KEY is not set" },
  ],
  problems: [],
};

type Call = { method: string; path: string; body: unknown };

/** A server at ``project``; ``routes`` answers the rest by "METHOD path". */
function server(project: { status: ProjectStatus; draft: unknown; library?: unknown[] }, routes: Record<string, unknown> = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      const body = init?.body instanceof Blob ? init.body : init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, path, body });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "/projects/demo") return json(project.status);
      if (method === "GET" && path.startsWith("/projects/demo/checkpoints/")) return json(project.draft);
      if (path === "/config") return json(SERVER);
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: ["openalex"] });
      const key = `${method} ${path.split("?")[0]}`;
      if (key in routes) return json(routes[key], 200);
      if (key === "GET /projects/demo/papers") return json({ papers: project.library ?? [] });
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

async function openGather(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  await screen.findByTestId("position");
}

describe("Gather page", () => {
  it("names the databases this review can use and links to the settings", async () => {
    server({ status: status("gather.upload", "not_started"), draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } });
    await openGather();
    expect(await screen.findByText("OpenAlex")).toBeInTheDocument();
    expect(screen.getByText(/Searches can use/)).toHaveTextContent(/can still\s+refuse requests; Test connections shows which answer/);
    await userEvent.click(screen.getByRole("button", { name: "Choose and test them on the Project page" }));
    expect(await screen.findByText(/Loading what this server can run|Configuration/)).toBeInTheDocument();
  });

  it("shows what the library holds under the library while searching is on (H13-8)", async () => {
    const library = [{ id: "p-1", title: "First paper", year: 2024, source: "arxiv", found_via: "search:r-1" }];
    const calls = server({
      status: status("gather.upload", "not_started"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [] },
      library,
    });
    await openGather();
    const holds = await screen.findByRole("region", { name: "What the library holds" });
    await userEvent.click(within(holds).getByRole("button", { name: "Show the counts" }));
    const found = await within(holds).findByRole("region", { name: "How found" });
    expect(within(found).getByRole("button", { name: "Database search: 1 paper" })).toBeInTheDocument();
    expect(within(holds).getByRole("button", { name: "arXiv: 1 paper" })).toBeInTheDocument();
    expect(calls.some((c) => c.method === "GET" && c.path === "/projects/demo/papers")).toBe(true);
  });

  it("uploads PDFs one at a time and shows the library", async () => {
    const project = {
      status: { ...status("gather.upload", "not_started"), papers: 0 },
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [] as unknown[] },
      library: [] as unknown[],
    };
    const calls = server(project, {
      "PUT /projects/demo/files/a.pdf": {
        items: [{ file: "a.pdf", ok: true, paper_id: "p-1", title: "First paper", duplicate: false, error: null }],
        library_size: 1,
        submitted: false,
        checkpoint: "gather.upload",
        status: "drafting", // sent with submit=false: the step is left drafting for the batch's last file
      },
      "POST /projects/demo/checkpoints/gather.upload/submit": { summary: "1 papers in the library", status: "awaiting_review" },
    });
    await openGather();
    expect(await screen.findByText("No papers in the library yet.")).toBeInTheDocument();
    project.draft.papers = [{ id: "p-1", title: "First paper", year: 2023, pages: 12 }];
    project.status = { ...status("gather.upload", "drafting"), papers: 1 }; // a.pdf left the step drafting
    project.library = [{ id: "p-1", title: "First paper", year: 2023, source: "upload", found_via: "upload", has_pdf: true }];
    const files = [new File(["%PDF-1"], "a.pdf", { type: "application/pdf" }), new File(["%PDF-1"], "b.pdf", { type: "application/pdf" })];
    await userEvent.upload(screen.getByLabelText("PDF files"), files);
    expect(await screen.findByText("1 added · 1 failed")).toBeInTheDocument();
    const problems = screen.getByRole("list", { name: "Upload problems" });
    expect(within(problems).getByText(/unexpected PUT/)).toBeInTheDocument();
    const puts = calls.filter((c) => c.method === "PUT");
    // one request per file, only the last submitting the step (#232): b.pdf failed, so the library
    // that a.pdf went into is submitted on its own afterwards
    expect(puts.map((c) => c.path)).toEqual([
      "/projects/demo/files/a.pdf?by=dana&submit=false",
      "/projects/demo/files/b.pdf?by=dana&batch=true",
    ]);
    expect(calls.filter((c) => c.method === "POST" && c.path === "/projects/demo/checkpoints/gather.upload/submit")).toHaveLength(1);
    expect(puts[0].body).toBeInstanceOf(Blob);
    // no second list of files: the added paper is marked New in the library itself
    expect(screen.queryByRole("list", { name: "Upload results" })).not.toBeInTheDocument();
    const panel = screen.getByRole("region", { name: /^Library/ });
    const row = await within(panel).findByTitle("First paper");
    expect(row).toHaveTextContent("New");
    expect(row).toHaveTextContent("2023");
    expect(row).toHaveAccessibleName("First paper, new, 2023, PDF");
    expect(within(panel).getByText("1 paper")).toBeInTheDocument();
    // the library's count (from the status) brings up Next
    expect(await screen.findByText(/Approves the library of 1 paper/)).toBeInTheDocument();
  });

  it("goes on to the database searches from the papers uploaded before Gather", async () => {
    const project = {
      status: status("gather.upload", "not_started"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "Early paper", year: 2023, pages: 4 }] as unknown[] },
    };
    const calls = server(project, {
      "POST /projects/demo/checkpoints/gather.upload/submit": { summary: "1 paper in the library", status: "awaiting_review" },
      "POST /projects/demo/checkpoints/gather.upload/approve": { checkpoint: "gather.search", status: "not_started" },
      "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-n" },
      "GET /projects/demo/jobs/job-n": { job_id: "job-n", state: "running" },
    });
    await openGather();
    expect(await screen.findByText(/Approves the library of 1 paper with your name/)).toBeInTheDocument();
    project.status = status("gather.search", "drafting");
    project.draft = { slug: "demo", checkpoint: "gather.search" } as never;
    await userEvent.click(screen.getByRole("button", { name: /Next: search the databases/ }));
    const posts = calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/"));
    expect(posts.map((c) => [c.path, c.body])).toEqual([
      ["/projects/demo/checkpoints/gather.upload/submit", { by: "dana" }],
      ["/projects/demo/checkpoints/gather.upload/approve", { by: "dana" }],
      ["/projects/demo/checkpoints/gather.search/run", {}],
    ]);
    expect(await screen.findByText("The agent is drafting and pilot-testing the queries…")).toBeInTheDocument();
  });

  it("goes on without a second submit once the library awaits review, and stops at a refusal", async () => {
    const calls = server(
      {
        status: { ...status("gather.upload", "awaiting_review"), papers: 2 },
        draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }, { id: "p-2", title: "B" }] },
      },
      {},
    );
    await openGather();
    expect(await screen.findByText(/Approves the library of 2 papers/)).toBeInTheDocument();
    // one way to approve, its own Next, with searching on too (H14-4)
    expect(screen.getByText(/to approve it with your name; the agent then drafts a query for each database/)).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Your decision" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Next: search the databases/ }));
    expect(await screen.findByText(/unexpected POST \/projects\/demo\/checkpoints\/gather.upload\/approve/)).toBeInTheDocument();
    const posts = calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/"));
    expect(posts.map((c) => c.path)).toEqual(["/projects/demo/checkpoints/gather.upload/approve"]);
  });

  it("stops before approving when the library cannot be submitted", async () => {
    const calls = server({
      status: status("gather.upload", "not_started"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: /Next: search the databases/ }));
    expect(await screen.findByText(/unexpected POST \/projects\/demo\/checkpoints\/gather.upload\/submit/)).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/")).map((c) => c.path)).toEqual([
      "/projects/demo/checkpoints/gather.upload/submit",
    ]);
  });

  it("shows why the query agent did not start once the library is approved", async () => {
    const project = {
      status: status("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] } as unknown,
    };
    server(project, { "POST /projects/demo/checkpoints/gather.upload/approve": { checkpoint: "gather.search", status: "not_started" } });
    await openGather();
    project.status = status("gather.search", "not_started");
    project.draft = { slug: "demo", checkpoint: "gather.search" };
    await userEvent.click(await screen.findByRole("button", { name: /Next: search the databases/ }));
    expect(await screen.findByText(/unexpected POST \/projects\/demo\/checkpoints\/gather.search\/run/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Draft the queries" })).toBeInTheDocument();
  });

  it("puts Next under the steps, not inside the Upload card", async () => {
    server({
      status: status("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather();
    const next = await screen.findByRole("button", { name: /Next: search the databases/ });
    expect(next.closest(".gather-next")).not.toBeNull();
    expect(next.closest("ol.gather")).toBeNull();
  });

  it("holds Next while searching is on, with the reason, when the review has no model connection (#995)", async () => {
    const calls = server({
      status: status("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    withoutModelConnection();
    await openGather();
    const next = await screen.findByRole("button", { name: /Next: search the databases/ });
    await waitFor(() => expect(next).toHaveAttribute("title", OWN_MODEL_NEEDED)); // approving starts the query agent
    expect(next).toBeDisabled();
    expect(calls.filter((c) => c.method === "POST" && c.path.includes("/checkpoints/"))).toEqual([]);
  });

  it("offers a read-only member no Next", async () => {
    server({
      status: { ...status("gather.upload", "awaiting_review"), role: "read-only" },
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather("rita");
    expect(await screen.findByRole("button", { name: /Next: search the databases/ })).toBeDisabled();
  });

  it("goes on to the searches from an empty library, saying what is lost without known papers (H13-1d)", async () => {
    const project = { status: { ...status("gather.upload", "not_started"), papers: 0 }, draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } };
    const calls = server(project, {
      "POST /projects/demo/checkpoints/gather.upload/submit": { summary: "0 papers in the library", status: "awaiting_review" },
      "POST /projects/demo/checkpoints/gather.upload/approve": { checkpoint: "gather.search", status: "not_started" },
      "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-1" },
      "GET /projects/demo/jobs/job-1": { job_id: "job-1", state: "running" },
    });
    await openGather();
    expect(await screen.findByText("No papers in the library yet.")).toBeInTheDocument();
    expect(screen.getByText(/Goes on without uploaded papers, with your name/)).toHaveTextContent("it cannot check that the queries find them");
    await userEvent.click(screen.getByRole("button", { name: /Next: search the databases/ }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/gather.search/run"))).toBe(true));
    expect(calls.filter((c) => c.method === "POST" && c.path.includes("/checkpoints/")).map((c) => c.path.split("/checkpoints/")[1])).toEqual(["gather.upload/submit", "gather.upload/approve", "gather.search/run"]);
  });

  it("offers the gap analysis once the library has papers (H13-2b)", async () => {
    server(
      { status: status("gather.upload", "not_started"), draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } },
      { "GET /projects/demo/gaps": { analysis: null } },
    );
    await openGather();
    const panel = await screen.findByRole("region", { name: "Gap analysis" });
    expect(await within(panel).findByRole("button", { name: "Run the gap analysis" })).toBeEnabled();
  });

  it("sends no extra submit when every file of a batch went in (#232)", async () => {
    const project = {
      status: { ...status("gather.upload", "not_started"), papers: 0 },
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [] as unknown[] },
      library: [] as unknown[],
    };
    const item = (file: string) => ({ file, ok: true, paper_id: `p-${file}`, title: file, duplicate: false, error: null });
    const calls = server(project, {
      "PUT /projects/demo/files/a.pdf": { items: [item("a.pdf")], library_size: 1, submitted: false, checkpoint: "gather.upload", status: "drafting" },
      "PUT /projects/demo/files/b.pdf": { items: [item("b.pdf")], library_size: 2, submitted: true, checkpoint: "gather.upload", status: "awaiting_review" },
    });
    await openGather();
    await screen.findByText("No papers in the library yet.");
    const files = ["a.pdf", "b.pdf"].map((n) => new File(["%PDF-1"], n, { type: "application/pdf" }));
    await userEvent.upload(screen.getByLabelText("PDF files"), files);
    expect(await screen.findByText("2 added")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST" && c.path.endsWith("/gather.upload/submit"))).toHaveLength(0);
    expect(calls.filter((c) => c.method === "PUT").map((c) => c.path)).toEqual([
      "/projects/demo/files/a.pdf?by=dana&submit=false",
      "/projects/demo/files/b.pdf?by=dana&batch=true",
    ]);
  });

  it("submits nothing when the last file fails at a step that is not the upload step (#232)", async () => {
    const project = {
      status: { ...status("gather.search", "drafting"), papers: 1 },
      draft: { slug: "demo", checkpoint: "gather.search", papers: [] as unknown[] },
      library: [] as unknown[],
    };
    const calls = server(project, {
      "PUT /projects/demo/files/a.pdf": {
        items: [{ file: "a.pdf", ok: true, paper_id: "p-1", title: "First paper", duplicate: false, error: null }],
        library_size: 2,
        submitted: false,
        checkpoint: "gather.search",
        status: "drafting",
      },
    });
    await openGather();
    await userEvent.click(await screen.findByRole("tab", { name: /Upload/ }).catch(() => screen.getByRole("button", { name: /Upload/ })));
    const files = ["a.pdf", "b.pdf"].map((n) => new File(["%PDF-1"], n, { type: "application/pdf" }));
    await userEvent.upload(await screen.findByLabelText("PDF files"), files);
    expect(await screen.findByText("1 added · 1 failed")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST" && c.path.endsWith("/gather.upload/submit"))).toHaveLength(0);
  });

  it("submits the library after a refused last file even when no earlier file went in (#232)", async () => {
    const project = {
      status: { ...status("gather.upload", "awaiting_review"), papers: 2 },
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [] as unknown[] },
      library: [] as unknown[],
    };
    const calls = server(project, {
      "PUT /projects/demo/files/a.pdf": {
        items: [{ file: "a.pdf", ok: false, paper_id: null, title: null, duplicate: false, error: "NoTextError: no text" }],
        library_size: 2,
        submitted: false,
        checkpoint: "gather.upload",
        status: "drafting",
      },
      "POST /projects/demo/checkpoints/gather.upload/submit": { summary: "2 papers in the library", status: "awaiting_review" },
    });
    await openGather();
    project.status = { ...status("gather.upload", "drafting"), papers: 2 }; // a.pdf reopened the step
    const files = ["a.pdf", "b.pdf"].map((n) => new File(["%PDF-1"], n, { type: "application/pdf" }));
    await userEvent.upload(await screen.findByLabelText("PDF files"), files);
    await screen.findByRole("list", { name: "Upload problems" });
    await waitFor(() => expect(calls.filter((c) => c.method === "POST" && c.path.endsWith("/gather.upload/submit"))).toHaveLength(1));
  });

  it("uploads papers from the Project page before Gather", async () => {
    const project = { status: { ...status("project", "not_started"), papers: 0 }, draft: null, library: [] as unknown[] };
    const calls = server(project, {
      "PUT /projects/demo/files/early.pdf": {
        items: [{ file: "early.pdf", ok: true, paper_id: "p-1", title: "Early paper", duplicate: false, error: null }],
        library_size: 1,
        submitted: false,
        checkpoint: "project",
        status: "not_started",
      },
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("heading", { name: /^Your papers/ })).toBeInTheDocument();
    project.status = { ...project.status, papers: 1 };
    project.library = [{ id: "p-1", title: "Early paper", year: 2024, source: "upload", found_via: "upload", has_pdf: true }];
    await userEvent.upload(screen.getByLabelText("PDF files"), [new File(["%PDF-1"], "early.pdf", { type: "application/pdf" })]);
    expect(await screen.findByText("1 added")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "PUT").map((c) => c.path)).toEqual(["/projects/demo/files/early.pdf?by=dana"]);
    expect(await screen.findByTitle("Early paper")).toHaveTextContent("New");
  });

  it("keeps the early upload card off the Project and Scoping pages once Gather has started", async () => {
    server({ status: status("gather.search", "not_started"), draft: null });
    const { unmount } = render(<StageView slug="demo" person="dana" view="project" onView={() => {}} />);
    expect(await screen.findByRole("button", { name: "Change budget…" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /^Your papers/ })).not.toBeInTheDocument();
    unmount();
    render(<StageView slug="demo" person="dana" view="scoping" onView={() => {}} />);
    expect(await screen.findByTestId("position")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /^Your papers/ })).not.toBeInTheDocument();
  });

  it("says the role is read-only, not to upload, on the Project page", async () => {
    server({ status: { ...status("project", "not_started"), role: "read-only" }, draft: null });
    render(<StageView slug="demo" person="rita" />);
    expect(await screen.findByRole("heading", { name: /^Your papers/ })).toBeInTheDocument();
    expect(screen.getByText("Add PDFs").closest("label")).toHaveAttribute("title", "Your role in this review is read-only, so you cannot upload.");
    expect(screen.getByLabelText("PDF files")).toBeDisabled();
  });

  it("says the role is read-only, not to upload", async () => {
    server({ status: { ...status("gather.upload", "not_started"), role: "read-only" }, draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } });
    await openGather("rita");
    expect((await screen.findByText("Add PDFs")).closest("label")).toHaveAttribute("title", "Your role in this review is read-only, so you cannot upload.");
    expect(screen.getByLabelText("PDF files")).toBeDisabled();
  });

  it("starts the query agent with the person's instructions and waits for the job", async () => {
    const project = { status: status("gather.search", "not_started"), draft: { slug: "demo", checkpoint: "gather.search", version: null } };
    const calls = server(project, {
      "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-1" },
      "GET /projects/demo/jobs/job-1": { job_id: "job-1", state: "done", result: { ok: true, stop_reason: "completed" } },
    });
    await openGather();
    await userEvent.type(await screen.findByLabelText("Instructions for the query agent"), "focus on 2020 onwards");
    await userEvent.click(screen.getByRole("button", { name: "Draft the queries" }));
    expect(await screen.findByText(/drafting and pilot-testing/)).toBeInTheDocument();
    const run = calls.find((c) => c.path.endsWith("/gather.search/run"));
    expect(run?.body).toEqual({ request: "focus on 2020 onwards" });
    await waitFor(() => expect(calls.some((c) => c.path === "/projects/demo/jobs/job-1")).toBe(true), { timeout: 3000 });
    await waitFor(() => expect(screen.queryByText(/drafting and pilot-testing/)).not.toBeInTheDocument());
  });

  it("lists the perspectives the agent says its queries miss (H13-1a)", async () => {
    const perspectives: QueryPlan["perspectives"] = [
      { kind: "field", name: "Cognitive science", why: "Studies the same limits as working memory.", terms: ["working memory", "discourse comprehension"] },
      { kind: "opposing", name: "Critiques of benchmarks", why: "May not use the word reasoning.", terms: [] },
    ];
    const draft = { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null };
    server({ status: status("gather.search", "awaiting_review"), draft: { ...draft, plan: { ...PLAN, perspectives } } });
    await openGather();
    const region = await screen.findByRole("region", { name: "Perspectives the queries may miss" });
    const items = within(region).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Another field's terms Cognitive science");
    expect(items[0]).toHaveTextContent("Studies the same limits as working memory.");
    expect(items[0]).toHaveTextContent("Terms: working memory · discourse comprehension");
    expect(items[1]).toHaveTextContent("An opposing view Critiques of benchmarks");
    expect(items[1]).not.toHaveTextContent("Terms:");
    expect(region).toHaveTextContent("You decide whether the search should cover them.");
  });

  it("shows no perspectives for a plan that names none, or from before they existed", async () => {
    const draft = { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null };
    for (const plan of [{ ...PLAN, perspectives: [] }, PLAN]) {
      server({ status: status("gather.search", "awaiting_review"), draft: { ...draft, plan } });
      await openGather();
      expect(await screen.findByText('"large language model" AND evaluation')).toBeInTheDocument();
      expect(screen.queryByRole("region", { name: "Perspectives the queries may miss" })).not.toBeInTheDocument();
      cleanup();
    }
  });

  it("shows the query plan and approves the queries from the dock", async () => {
    const project = {
      status: status("gather.search", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null, plan: PLAN },
    };
    const calls = server(project, {
      // approving the queries reopens the checkpoint for the searches, as the server does
      get "POST /projects/demo/checkpoints/gather.search/approve-queries"() {
        project.status = status("gather.search", "drafting");
        return { approved_plan: 1, checkpoint: "gather.search", status: "drafting" };
      },
    });
    await openGather();
    expect(await screen.findByText('"large language model" AND evaluation')).toBeInTheDocument();
    expect(screen.getByText("5,321 hits · 1 of 1 seeds found")).toBeInTheDocument();
    expect(screen.getByText("Pilot skipped: turned off for this review")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Approve the search results/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve queries" }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/approve-queries"))).toBe(true));
    expect(calls.find((c) => c.path.endsWith("/approve-queries"))?.body).toEqual({ by: "dana" });
    expect(await screen.findByText(/Queries of plan v1 approved/)).toBeInTheDocument();
  });

  it("edits a query and saves it to be checked again", async () => {
    const project = {
      status: status("gather.search", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null, plan: PLAN } as Record<string, unknown>,
    };
    const calls = server(project, {
      "PUT /projects/demo/checkpoints/gather.search/plan": { job_id: "job-e" },
      "GET /projects/demo/jobs/job-e": { job_id: "job-e", state: "running" },
    });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Edit the arXiv query" }));
    const box = screen.getByRole("textbox", { name: "arXiv query" });
    expect(screen.getByRole("button", { name: /Save and check/ })).toBeDisabled(); // nothing changed yet
    await userEvent.clear(box);
    await userEvent.type(box, "ti:benchmark");
    await userEvent.click(screen.getByRole("button", { name: "Save and check the query" }));
    const put = calls.find((c) => c.method === "PUT");
    expect(put).toEqual({
      method: "PUT",
      path: "/projects/demo/checkpoints/gather.search/plan",
      // the query it replaces is named, so the right one changes when a database has several
      body: { by: "dana", queries: [{ database: "arxiv", query: "ti:benchmark", was: 'all:"large language model"' }], remove: [] },
    });
    expect(await screen.findByText("Checking your queries on each database…")).toBeInTheDocument();
  });

  const reviewing = (plan: QueryPlan) => ({
    status: status("gather.search", "awaiting_review"),
    draft: { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null, plan } as Record<string, unknown>,
  });
  const PUT_PLAN = { "PUT /projects/demo/checkpoints/gather.search/plan": { job_id: "job-e" }, "GET /projects/demo/jobs/job-e": { job_id: "job-e", state: "running" } };

  it("gives the typed query back when the save fails, and holds Approve queries while it is unsaved (#243)", async () => {
    const failed = { job_id: "job-e", state: "failed", error: "arXiv did not answer" };
    server(reviewing(PLAN), { ...PUT_PLAN, "GET /projects/demo/jobs/job-e": failed });
    await openGather();
    const approve = await screen.findByRole("button", { name: "Approve queries" });
    expect(approve).toBeEnabled();
    await userEvent.click(await screen.findByRole("button", { name: "Edit the arXiv query" }));
    // an open edit holds the approval, which would run the saved queries and not the typed one
    expect(approve).toBeDisabled();
    expect(screen.getByText("Save or cancel your changes to the queries before approving them.")).toBeInTheDocument();
    const box = screen.getByRole("textbox", { name: "arXiv query" });
    await userEvent.clear(box);
    await userEvent.type(box, "ti:benchmark");
    await userEvent.click(screen.getByRole("button", { name: "Save and check the query" }));
    // the job fails: the page says why, and the box is back with what was typed
    expect(await screen.findByText(/arXiv did not answer/, {}, { timeout: 4000 })).toBeInTheDocument();
    expect(await screen.findByRole("textbox", { name: "arXiv query" })).toHaveValue("ti:benchmark");
    expect(screen.getByRole("button", { name: "Approve queries" })).toBeDisabled();
    // cancelling drops the edit and frees the approval
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "arXiv query" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve queries" })).toBeEnabled();
    expect(screen.queryByText("Save or cancel your changes to the queries before approving them.")).not.toBeInTheDocument();
  });

  it("starts the new plan version with no edits open once the save has worked (#243)", async () => {
    // review of #750, R1-1: the job finishes and the draft comes back as the next version
    const project = reviewing(PLAN);
    const done = { job_id: "job-e", state: "done", result: { ok: true, stop_reason: "completed" } };
    server(project, { ...PUT_PLAN, "GET /projects/demo/jobs/job-e": done });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Edit the arXiv query" }));
    const box = screen.getByRole("textbox", { name: "arXiv query" });
    await userEvent.clear(box);
    await userEvent.type(box, "ti:benchmark");
    const saved = { ...PLAN, queries: PLAN.queries.map((q) => (q.database === "arxiv" ? { ...q, query: "ti:benchmark" } : q)) };
    project.draft = { ...project.draft, version: 2, plan: saved };
    await userEvent.click(screen.getByRole("button", { name: "Save and check the query" }));
    // while the job runs the approval waits, and the line does not ask for a save that is under way
    expect(await screen.findByText("Your changes to the queries are being checked. Approve them once that is done.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve queries" })).toBeDisabled();
    // version 2 arrives: the edit is closed and the approval is free
    await waitFor(() => expect(screen.getByRole("button", { name: "Approve queries" })).toBeEnabled(), { timeout: 4000 });
    expect(screen.queryByRole("textbox", { name: "arXiv query" })).not.toBeInTheDocument();
    expect(screen.getByText("ti:benchmark")).toBeInTheDocument();
    expect(screen.queryByText(/changes to the queries/)).not.toBeInTheDocument();
  });

  it("adds a query of the person's own, removes one and edits the right one of two (H13-1c)", async () => {
    const second = { database: "arxiv", query: "ti:benchmark", rationale: "Added by dana.", check: null };
    const calls = server(reviewing({ ...PLAN, queries: [...PLAN.queries, second] }), PUT_PLAN);
    await openGather();
    // the second arXiv query is told apart from the first
    await userEvent.click(await screen.findByRole("button", { name: "Edit the arXiv query 2" }));
    await userEvent.type(screen.getByRole("textbox", { name: "arXiv query 2" }), " AND abs:context");
    await userEvent.click(screen.getByRole("button", { name: "Remove the OpenAlex query" }));
    expect(screen.getByRole("button", { name: "Keep the OpenAlex query" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add a query of your own" }));
    const save = screen.getByRole("button", { name: "Save and check the queries" });
    expect(save).toBeDisabled(); // the new query is still empty
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Database of your query 1" }), "pubmed");
    await userEvent.type(screen.getByRole("textbox", { name: "Your query 1" }), "benchmark[[tiab]"); // "[[" types one bracket
    expect(screen.getByText("Every query runs once on its database when you save. Save before you approve.")).toBeInTheDocument();
    await userEvent.click(save);
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      by: "dana",
      queries: [
        { database: "arxiv", query: "ti:benchmark AND abs:context", was: "ti:benchmark" },
        { database: "pubmed", query: "benchmark[tiab]", add: true },
      ],
      remove: [{ database: "openalex", query: '"large language model" AND evaluation' }],
    });
  });

  it("does not let the last query be removed, and Cancel drops every pending change", async () => {
    server(reviewing({ ...PLAN, queries: [PLAN.queries[0]] }), PUT_PLAN);
    await openGather();
    expect(await screen.findByRole("button", { name: "Remove the OpenAlex query" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Add a query of your own" }));
    // with a second query pending, the first may go
    await userEvent.click(screen.getByRole("button", { name: "Remove the OpenAlex query" }));
    await userEvent.click(screen.getByRole("button", { name: "Edit the keywords" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "Your query 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Concept 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Keep the OpenAlex query" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Save/ })).not.toBeInTheDocument();
  });

  it("edits the keywords and saves them without a search (H13-1c)", async () => {
    const calls = server(reviewing(PLAN), PUT_PLAN);
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Edit the keywords" }));
    const save = screen.getByRole("button", { name: "Save the keywords" });
    expect(save).toBeDisabled(); // nothing changed yet
    const terms = screen.getByRole("textbox", { name: "Keywords of concept 1" });
    expect(terms).toHaveValue("large language model\nLLM");
    await userEvent.type(terms, "\nfoundation model; FM\nLLM"); // a semicolon is part of a keyword
    await userEvent.click(screen.getByRole("button", { name: "Add a concept" }));
    expect(save).toBeDisabled(); // the new concept has no name or keywords yet
    await userEvent.type(screen.getByRole("textbox", { name: "Concept 2" }), "evaluation");
    await userEvent.type(screen.getByRole("textbox", { name: "Keywords of concept 2" }), "benchmark");
    expect(screen.getByText("Saving keywords runs no search.")).toBeInTheDocument();
    // a query opened and left as it was does not make this a save that runs searches
    await userEvent.click(screen.getByRole("button", { name: "Edit the arXiv query" }));
    expect(screen.getByRole("button", { name: "Save the keywords" })).toBeEnabled();
    expect(screen.getByText("Saving keywords runs no search.")).toBeInTheDocument();
    await userEvent.click(save);
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      by: "dana",
      queries: [],
      remove: [],
      concepts: [
        { name: "LLM", terms: ["large language model", "LLM", "foundation model; FM"] }, // the repeat is dropped
        { name: "evaluation", terms: ["benchmark"] },
      ],
    });
    expect(await screen.findByText("Saving your keywords…")).toBeInTheDocument();
  });

  it("offers no plan controls on a plan that is only shown", async () => {
    const draft = { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: "dana", plan: PLAN, runs: [] };
    server({ status: status("gather.search", "drafting"), draft });
    await openGather();
    expect(await screen.findByText('"large language model" AND evaluation')).toBeInTheDocument();
    for (const name of [/^Edit/, /^Remove/, "Add a query of your own"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });

  it("cancels an edit, and offers a read-only member no edit", async () => {
    const draft = { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null, plan: PLAN };
    server({ status: status("gather.search", "awaiting_review"), draft });
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit the OpenAlex query" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "OpenAlex query" })).not.toBeInTheDocument();
    expect(screen.getByText('"large language model" AND evaluation')).toBeInTheDocument();
    unmount();
    server({ status: { ...status("gather.search", "awaiting_review"), role: "read-only" }, draft });
    await openGather("rita");
    expect(await screen.findByRole("button", { name: "Edit the OpenAlex query" })).toBeDisabled();
  });

  it("offers no editing once the queries are approved", async () => {
    server({
      status: status("gather.search", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.search", version: 1, queries_approved_by: "dana", plan: PLAN, runs: [] },
    });
    await openGather();
    expect(await screen.findByText(/The searches ran/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Edit the/ })).not.toBeInTheDocument();
  });

  it("goes back to the uploads from a finished step", async () => {
    const project = { status: status("gather.search", "not_started"), draft: null as unknown };
    const calls = server(project, { "POST /projects/demo/go-back": { checkpoint: "gather.upload", status: "awaiting_review" } });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: /Go back to Upload/ }));
    // only finished steps: not the current one (Search) or the one ahead (Snowball)
    expect(screen.queryByRole("button", { name: /Go back to (Search|Snowball)/ })).not.toBeInTheDocument();
    const confirm = screen.getByRole("group", { name: "Go back to Upload" });
    expect(confirm).toHaveTextContent("The steps after it run again once you approve it");
    await userEvent.type(within(confirm).getByLabelText("Why (optional)"), "two more papers");
    project.status = status("gather.upload", "awaiting_review");
    await userEvent.click(within(confirm).getByRole("button", { name: "Go back to Upload" }));
    const post = calls.find((c) => c.path === "/projects/demo/go-back");
    expect(post?.body).toEqual({ by: "dana", to: "gather.upload", note: "two more papers" });
    expect(await screen.findByText(/Back at Upload\. Change what you need/)).toBeInTheDocument();
    expect(await screen.findByTestId("position")).toHaveTextContent("Gather: upload · waiting for you");
  });

  it("keeps the confirm open with the reason when going back is refused", async () => {
    server({ status: status("gather.search", "not_started"), draft: null });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: /Go back to Upload/ }));
    const confirm = screen.getByRole("group", { name: "Go back to Upload" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Go back to Upload" }));
    expect(await within(confirm).findByText(/unexpected POST \/projects\/demo\/go-back/)).toBeInTheDocument();
    expect(screen.queryByText(/Back at Upload/)).not.toBeInTheDocument();
  });

  it("goes back to an earlier stage from its page, which a read-only member cannot", async () => {
    server({ status: status("gather.search", "not_started"), draft: null });
    const { unmount } = render(<StageView slug="demo" person="dana" view="scoping" onView={() => {}} />);
    expect(await screen.findByRole("button", { name: /Go back to Scoping/ })).toBeEnabled();
    unmount();
    server({ status: { ...status("gather.search", "not_started"), role: "read-only" }, draft: null });
    render(<StageView slug="demo" person="rita" view="scoping" onView={() => {}} />);
    expect(await screen.findByRole("button", { name: /Go back to Scoping/ })).toBeDisabled();
  });

  it("offers no going back on the current stage or a later one", async () => {
    server({ status: status("scoping", "awaiting_review"), draft: null });
    const { unmount } = render(<StageView slug="demo" person="dana" view="scoping" onView={() => {}} />);
    await screen.findByTestId("position");
    expect(screen.queryByRole("button", { name: /Go back to/ })).not.toBeInTheDocument();
    unmount();
    render(<StageView slug="demo" person="dana" view="filter" onView={() => {}} />);
    await screen.findByTestId("position");
    expect(screen.queryByRole("button", { name: /Go back to/ })).not.toBeInTheDocument();
  });

  it("runs the approved queries", async () => {
    const calls = server(
      {
        status: status("gather.search", "drafting"),
        draft: { slug: "demo", checkpoint: "gather.search", version: 1, queries_approved_by: "dana", plan: PLAN, runs: [] },
      },
      { "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-2" } },
    );
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Run the searches" }));
    expect(calls.find((c) => c.path.endsWith("/gather.search/run"))?.body).toEqual({});
    expect(await screen.findByText("Running the approved queries…")).toBeInTheDocument();
  });

  it("holds the search and snowball runs, with the reason, when the review has no model connection (#995)", async () => {
    let calls = server({
      status: status("gather.search", "drafting"),
      draft: { slug: "demo", checkpoint: "gather.search", version: 1, queries_approved_by: "dana", plan: PLAN, runs: [] },
    });
    withoutModelConnection();
    await openGather();
    const searches = await screen.findByRole("button", { name: "Run the searches" });
    await waitFor(() => expect(searches).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(searches).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
    cleanup();
    calls = server({ status: status("gather.search", "not_started"), draft: { slug: "demo", checkpoint: "gather.search", version: null } });
    withoutModelConnection();
    await openGather();
    const draft = await screen.findByRole("button", { name: "Draft the queries" });
    await waitFor(() => expect(draft).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(draft).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
    cleanup();
    calls = server({ status: status("gather.snowball", "not_started"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } });
    withoutModelConnection();
    await openGather();
    const lookup = await screen.findByRole("button", { name: "Look up citations" });
    await waitFor(() => expect(lookup).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(lookup).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
  });

  it("offers a read-only member no run and no approval (H12-2b)", async () => {
    const readOnly = (checkpoint: string, state: ProjectStatus["status"]) => ({ ...status(checkpoint, state), role: "read-only" as const });
    server({ status: readOnly("gather.search", "drafting"), draft: { slug: "demo", checkpoint: "gather.search", version: 1, queries_approved_by: "dana", plan: PLAN, runs: [] } });
    await openGather();
    expect(await screen.findByRole("button", { name: "Run the searches" })).toBeDisabled();
    cleanup();
    server({ status: readOnly("gather.search", "not_started"), draft: { slug: "demo", checkpoint: "gather.search", version: null } });
    await openGather();
    expect(await screen.findByRole("button", { name: "Draft the queries" })).toBeDisabled();
    cleanup();
    server({
      status: readOnly("gather.search", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 1, text: "…", queries_approved_by: null, plan: PLAN },
    });
    await openGather();
    expect(await screen.findByRole("button", { name: "Approve queries" })).toBeDisabled();
    expect(screen.getByText(/Your role in this review is read-only/)).toBeInTheDocument();
  });

  it("shows the search results for approval", async () => {
    const calls = server(
      {
        status: status("gather.search", "awaiting_review"),
        draft: {
          slug: "demo",
          checkpoint: "gather.search",
          version: 1,
          queries_approved_by: "dana",
          plan: PLAN,
          runs: [
            { run_id: "s-3", database: "openalex", status: "ok", hits: 25, total: 5321, reason: null },
            { run_id: "s-4", database: "arxiv", status: "skipped", hits: 0, total: null, reason: "turned off for this review" },
          ],
          identification: { records_from_databases: 25, records_from_uploads: 1, duplicates_removed: 2, records_after_duplicates_removed: 24, records_from_citation_searching: 0, missing_plans: [3] },
        },
      },
      { "POST /projects/demo/checkpoints/gather.search/approve": { approved: "gather.search", checkpoint: "gather.snowball", status: "not_started", done: false, brief_version: null } },
    );
    await openGather();
    const table = await screen.findByRole("table", { name: "Search results" });
    expect(within(table).getByText("skipped: turned off for this review")).toBeInTheDocument();
    expect(within(table).getByText("5,321")).toBeInTheDocument();
    expect(screen.getByTestId("identification")).toHaveTextContent("2 duplicates removed; 24 left");
    expect(screen.getByTestId("identification")).toHaveTextContent("The file of query plan v3 is missing");
    await userEvent.click(screen.getByRole("button", { name: "Approve the search results" }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/gather.search/approve"))).toBe(true));
  });

  it("shows the snowball selection with the agent's reasons", async () => {
    server({
      status: status("gather.snowball", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.snowball", document: "snowball", version: 1, text: "…", draft: SNOWBALL },
    });
    await openGather();
    expect(await screen.findByText("Picked paper")).toBeInTheDocument();
    expect(screen.getByText("Evaluates LLMs on long documents")).toBeInTheDocument();
    expect(screen.getByText(/2024 · ACL · cited by p-1 \(OpenAlex\)/)).toBeInTheDocument();
    expect(screen.getByText("1 other candidate")).toBeInTheDocument();
    expect(screen.getByText("semantic_scholar: HTTP 429")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve the selection" })).toBeEnabled();
  });

  it("starts the snowball lookups", async () => {
    const calls = server(
      { status: status("gather.snowball", "not_started"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } },
      { "POST /projects/demo/checkpoints/gather.snowball/run": { job_id: "job-3" } },
    );
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Look up citations" }));
    expect(calls.find((c) => c.path.endsWith("/gather.snowball/run"))?.body).toEqual({});
    expect(await screen.findByText(/Looking up references and citations/)).toBeInTheDocument();
  });

  it("offers to resume a run that left the step drafting, instead of a spinner", async () => {
    const calls = server(
      { status: status("gather.search", "drafting"), draft: { slug: "demo", checkpoint: "gather.search", version: null } },
      { "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-4" } },
    );
    await openGather();
    expect(await screen.findByText(/Drafting the queries has not finished/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Resume drafting the queries" }));
    expect(calls.find((c) => c.path.endsWith("/gather.search/run"))?.body).toEqual({});
  });

  it("offers to resume searches that stopped part way, and resumes them with the approved queries (#182 R2-1)", async () => {
    const calls = server(
      {
        status: status("gather.search", "drafting"),
        draft: {
          slug: "demo",
          checkpoint: "gather.search",
          version: 1,
          queries_approved_by: "dana",
          plan: PLAN,
          runs: [{ run_id: "s-3", database: "openalex", status: "ok", hits: 25, total: 5321, reason: null }],
        },
      },
      { "POST /projects/demo/checkpoints/gather.search/run": { job_id: "job-9" } },
    );
    await openGather();
    const resume = await screen.findByRole("button", { name: "Resume the searches" });
    expect(resume).toBeEnabled();
    await userEvent.click(resume);
    await waitFor(() =>
      expect(calls.find((c) => c.method === "POST" && c.path === "/projects/demo/checkpoints/gather.search/run")?.body).toEqual({}),
    );
  });

  it("offers to resume a snowball run that left the step drafting", async () => {
    server({ status: status("gather.snowball", "drafting"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } });
    await openGather();
    expect(await screen.findByRole("button", { name: "Resume the citation lookup" })).toBeEnabled();
    expect(screen.queryByText(/Looking up references/)).not.toBeInTheDocument();
  });

  it("holds a resume, with the reason, without a model connection (#995)", async () => {
    server({ status: status("gather.snowball", "drafting"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } });
    withoutModelConnection();
    await openGather();
    const resume = await screen.findByRole("button", { name: "Resume the citation lookup" });
    await waitFor(() => expect(resume).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(resume).toBeDisabled();
  });

  it.each([
    [{ job_id: "job-5", state: "failed", error: "RuntimeError: boom" }, "RuntimeError: boom"],
    [
      { job_id: "job-5", state: "done", result: { ok: false, stop_reason: "budget", reason: "the budget of $25.00 would be passed" } },
      "The run stopped: the budget of $25.00 would be passed",
    ],
  ])("says why a run failed and reloads the step", async (job, message) => {
    const calls = server(
      { status: status("gather.snowball", "not_started"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } },
      { "POST /projects/demo/checkpoints/gather.snowball/run": { job_id: "job-5" }, "GET /projects/demo/jobs/job-5": job },
    );
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Look up citations" }));
    const loads = () => calls.filter((c) => c.method === "GET" && c.path === "/projects/demo").length;
    const before = loads();
    expect(await screen.findByText(message, {}, { timeout: 3000 })).toBeInTheDocument();
    await waitFor(() => expect(loads()).toBeGreaterThan(before));
  });

  it("gives up on a job it cannot reach after five tries", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server(
        { status: status("gather.snowball", "not_started"), draft: { slug: "demo", checkpoint: "gather.snowball", version: null } },
        { "POST /projects/demo/checkpoints/gather.snowball/run": { job_id: "job-6" } }, // the job route answers 404
      );
      await openGather();
      await userEvent.click(await screen.findByRole("button", { name: "Look up citations" }));
      for (let i = 0; i < 6; i += 1) await vi.advanceTimersByTimeAsync(1000);
      expect(await screen.findByText(/Lost track of the run: unexpected GET/)).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the text of a draft the server could not read", async () => {
    server({
      status: status("gather.snowball", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.snowball", document: "snowball", version: 2, text: "candidates: [broken" },
    });
    await openGather();
    expect(await screen.findByTestId("raw-draft")).toHaveTextContent("candidates: [broken");
    expect(screen.queryByRole("button", { name: "Look up citations" })).not.toBeInTheDocument();
  });

  it("shows the text of a query plan the server could not read (#182 R2-2)", async () => {
    // awaiting review with no structured `plan`: the page falls back to the text as written
    server({
      status: status("gather.search", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.search", document: "query_plan", version: 2, text: "queries: [broken" },
    });
    await openGather();
    expect(await screen.findByTestId("raw-draft")).toHaveTextContent("queries: [broken");
  });

  it("shows the counts and the missing plan when no plan file is left at all (#308)", async () => {
    // review of #741, R1-1: the view now sends the counts with no plan; the page shows them
    server({
      status: status("gather.search", "not_started"),
      draft: {
        slug: "demo",
        checkpoint: "gather.search",
        version: null,
        identification: { records_from_databases: 9, records_from_uploads: 1, duplicates_removed: 2, records_after_duplicates_removed: 8, records_from_citation_searching: 0, missing_plans: [1] },
      },
    });
    await openGather();
    const line = await screen.findByTestId("identification");
    expect(line).toHaveTextContent("9 records from databases and 1 uploaded; 2 duplicates removed; 8 left.");
    expect(line).toHaveTextContent("The file of query plan v1 is missing");
    expect(screen.getByRole("button", { name: "Draft the queries" })).toBeInTheDocument();
  });

  it("names a query plan whose file is missing beside the counts (#308 R2-2)", () => {
    expect(missingPlans({ missing_plans: [2] })).toBe(
      " The file of query plan v2 is missing: its records are counted, but its queries cannot be shown.",
    );
    expect(missingPlans({ missing_plans: [2, 5] })).toContain("query plans v2, v5 are missing");
    // read defensively: an older server, or a broken value, adds nothing
    expect(missingPlans({})).toBe("");
    expect(missingPlans({ missing_plans: [] })).toBe("");
    expect(missingPlans({ missing_plans: "2" })).toBe("");
  });

  it("lists the papers a search run returned and opens one in the viewer", async () => {
    server(
      {
        status: status("gather.search", "awaiting_review"),
        draft: {
          slug: "demo",
          checkpoint: "gather.search",
          version: 1,
          queries_approved_by: "dana",
          plan: PLAN,
          runs: [{ run_id: "s-3", database: "openalex", status: "ok", hits: 1, total: 5321, reason: null }],
        },
      },
      {
        "GET /projects/demo/searches/s-3": {
          run_id: "s-3",
          database: "openalex",
          query: "q",
          status: "ok",
          records: [{ id: "openalex-W9", title: "A retrieved paper", year: 2023, abstract: "Retrieved abstract.", source: "openalex" }],
        },
      },
    );
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Show papers" }));
    await userEvent.click(await screen.findByRole("button", { name: "A retrieved paper" }));
    expect(await screen.findByRole("dialog", { name: "A retrieved paper" })).toBeInTheDocument();
    expect(screen.getByText("Retrieved abstract.")).toBeInTheDocument();
  });

  it("says why a search run's papers cannot be shown", async () => {
    // the run's records load with useLoad; no route for them here, so the server refuses
    server({
      status: status("gather.search", "awaiting_review"),
      draft: {
        slug: "demo",
        checkpoint: "gather.search",
        version: 1,
        queries_approved_by: "dana",
        plan: PLAN,
        runs: [{ run_id: "s-3", database: "openalex", status: "ok", hits: 1, total: 5321, reason: null }],
      },
    });
    await openGather();
    await userEvent.click(await screen.findByRole("button", { name: "Show papers" }));
    expect(await screen.findByText(/unexpected GET \/projects\/demo\/searches\/s-3/)).toBeInTheDocument();
    expect(screen.queryByText("Loading the papers…")).not.toBeInTheDocument();
  });

  it("lists the whole library with where each paper came from", async () => {
    server(
      { status: { ...status("gather.snowball", "not_started"), papers: 3 }, draft: { slug: "demo", checkpoint: "gather.snowball", version: null } },
      {
        "GET /projects/demo/papers": {
          papers: [
            { id: "p-1", title: "Uploaded one", year: 2025, source: "upload", found_via: "upload", has_pdf: true },
            { id: "openalex-W1", title: "Searched one", year: 2024, source: "openalex", found_via: "search", has_pdf: false },
            { id: "openalex-W2", title: "Snowballed one", year: 2023, source: "openalex", found_via: "snowball", has_pdf: false },
          ],
        },
        "GET /projects/demo/papers/p-1": { id: "p-1", title: "Uploaded one", has_pdf: true, pages: 3 },
      },
    );
    await openGather();
    expect(await screen.findByTitle("Searched one")).toBeInTheDocument();
    // grouped by where each came from, with a count, instead of the origin on every row
    expect(screen.getByRole("region", { name: "Uploaded: 1" })).toContainElement(screen.getByTitle("Uploaded one"));
    expect(screen.getByRole("region", { name: "OpenAlex: 1" })).toContainElement(screen.getByTitle("Searched one"));
    expect(screen.getByRole("region", { name: "Snowball (OpenAlex): 1" })).toContainElement(screen.getByTitle("Snowballed one"));
    expect(screen.getByTitle("Uploaded one")).toHaveTextContent("PDF");
    expect(screen.queryByLabelText("Find in the library")).not.toBeInTheDocument(); // only from 7 papers
    expect(screen.getByLabelText("PDF files")).toBeEnabled(); // more can be added at any gather step
    await userEvent.click(screen.getByTitle("Uploaded one"));
    expect(await screen.findByTitle("PDF of Uploaded one")).toBeInTheDocument();
  });

  it("marks every step done once the review is past gather", async () => {
    server({
      status: status("filter", "not_started"),
      draft: { slug: "demo", checkpoint: "filter" },
      library: [{ id: "p-1", title: "Kept paper", year: 2022, source: "upload", found_via: "upload", has_pdf: true }],
    });
    await openGather();
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    expect(await screen.findAllByText("Done", { selector: ".pill" })).toHaveLength(3);
    // past gather the library is listed, without an upload
    const panel = await screen.findByRole("region", { name: /^Library/ });
    expect(await within(panel).findByTitle("Kept paper")).toBeInTheDocument();
    expect(screen.queryByLabelText("PDF files")).not.toBeInTheDocument();
  });

  it("finds a paper by title in a long library", async () => {
    const library = Array.from({ length: 8 }, (_, i) => ({ id: `p-${i}`, title: i === 5 ? "Who knew what: a benchmark" : `Paper ${i}`, source: "upload", found_via: "upload" }));
    server({ status: { ...status("gather.search", "not_started"), papers: 8 }, draft: null, library });
    await openGather();
    const find = await screen.findByLabelText("Find in the library");
    await userEvent.type(find, "WHO KNEW");
    expect(screen.getByTitle("Who knew what: a benchmark")).toBeInTheDocument();
    expect(screen.queryByTitle("Paper 1")).not.toBeInTheDocument();
    await userEvent.type(find, "zzz");
    expect(screen.getByText("No title matches.")).toBeInTheDocument();
  });

  it("keeps the upload while the library awaits review", async () => {
    server({
      status: status("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "First paper", year: 2023, pages: 4 }] },
    });
    await openGather();
    expect(await screen.findByText(/come back to you to check again/)).toBeInTheDocument();
    expect(screen.getByLabelText("PDF files")).toBeEnabled();
    expect(screen.queryByText(/The library:/)).not.toBeInTheDocument(); // no collapsible list any more
  });
});

describe("Gather page with searching switched off (H2-16b)", () => {
  const off = (checkpoint: string, state: ProjectStatus["status"]): ProjectStatus => ({ ...status(checkpoint, state), search: false });

  it("offers no Next on an empty library: with searching off there would be nothing to screen", async () => {
    server({ status: { ...off("gather.upload", "not_started"), papers: 0 }, draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } });
    await openGather();
    expect(await screen.findByRole("heading", { name: "Upload" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Next/ })).not.toBeInTheDocument();
  });

  it("shows the Upload step alone and no databases line", async () => {
    server({ status: off("gather.upload", "not_started"), draft: { slug: "demo", checkpoint: "gather.upload", papers: [] } });
    await openGather();
    expect(await screen.findByRole("heading", { name: "Upload" })).toBeInTheDocument();
    expect(document.querySelector("ol.gather")).toBeNull(); // no step list: the library is the page
    expect(screen.queryByRole("heading", { name: "Search" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Snowball" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Searches can use/)).not.toBeInTheDocument();
    expect(screen.getByText(/Papers come in by upload only: searching the databases is switched off/)).toBeInTheDocument();
    const library = screen.getByRole("region", { name: "Your library" });
    expect(await within(library).findByText(/Drop your PDFs here, or use Add PDFs/)).toBeInTheDocument();
  });

  it("draws only the rows near the view of a long library, and finds any paper by title (H14-3b)", async () => {
    const library = Array.from({ length: 3000 }, (_, i) => ({
      id: `p-${i}`,
      title: `Paper ${String(i).padStart(4, "0")}`,
      year: 2020,
      pages: 10,
      has_pdf: true,
      has_text: true,
      source: "upload",
      found_via: "upload",
    }));
    server({ status: { ...off("gather.upload", "not_started"), papers: 3000 }, draft: null, library });
    await openGather();
    const region = await screen.findByRole("region", { name: "Your library" }, { timeout: 5000 });
    const table = await within(region).findByRole("table");
    const papers = () => within(table).queryAllByRole("button", { name: /^Paper \d{4}$/ });
    // the totals count every paper; the table draws a few dozen rows and leaves room for the rest
    expect(region).toHaveTextContent("3000 papers");
    expect(papers().length).toBeGreaterThan(10);
    expect(papers().length).toBeLessThan(100);
    expect(table.querySelector("tr[data-spacer]")).not.toBeNull();
    // a screen reader hears all 3,000 rows and each drawn row's place (the header is row 1)
    expect(table).toHaveAttribute("aria-rowcount", "3001");
    expect(within(table).getByRole("button", { name: "Paper 0000" }).closest("tr")).toHaveAttribute("aria-rowindex", "2");
    // a paper far down is drawn once the title box narrows the list to it
    await userEvent.type(within(region).getByRole("searchbox"), "Paper 2999");
    expect(papers().map((b) => b.textContent)).toEqual(["Paper 2999"]);
    expect(table.querySelector("tr[data-spacer]")).toBeNull();
  });

  it("lists the library as a table with totals, sorted by any column", async () => {
    const library = [
      { id: "p-1", title: "Beta study", year: 2024, pages: 10, has_pdf: true, has_text: true, source: "upload", found_via: "upload" },
      { id: "p-2", title: "Alpha study", year: 2021, pages: 30, has_pdf: true, has_text: false, source: "upload", found_via: "upload" },
      { id: "p-3", title: "Gamma study", year: null, pages: 50, has_pdf: true, has_text: true, source: "upload", found_via: "upload", text_problems: ["3 pages have no text out of 50: they may be scanned images."] },
    ];
    server({ status: { ...off("gather.upload", "not_started"), papers: 3 }, draft: null, library });
    await openGather();
    const region = screen.getByRole("region", { name: "Your library" });
    const table = await within(region).findByRole("table");
    const titles = () => within(table).getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("cell")[0].textContent);
    expect(titles()).toEqual(["Alpha study", "Beta study", "Gamma study"]);
    // the unread paper's 30 pages are not counted as read
    expect(region).toHaveTextContent("3 papers · 60 pages read · 2021–2024 · 1 without text");
    expect(within(table).getByText("Not read")).toBeInTheDocument();
    // a PDF whose text read badly is marked, with why (H13-11); the others are "Read"
    expect(within(table).getByText("Read poorly")).toHaveAttribute("title", "3 pages have no text out of 50: they may be scanned images.");
    expect(within(table).getAllByText("Read")).toHaveLength(1);
    const sortBy = (name: string) => userEvent.click(within(table).getByRole("button", { name: new RegExp(`^${name}`) }));
    await sortBy("Year");
    expect(titles()).toEqual(["Beta study", "Alpha study", "Gamma study"]); // newest first, unknown year last
    await sortBy("Year");
    expect(titles()).toEqual(["Alpha study", "Beta study", "Gamma study"]); // oldest first, unknown year still last
    await sortBy("Pages");
    expect(titles()).toEqual(["Gamma study", "Alpha study", "Beta study"]); // most pages first
    await sortBy("Title");
    expect(titles()).toEqual(["Alpha study", "Beta study", "Gamma study"]);
    await sortBy("Title");
    expect(titles()).toEqual(["Gamma study", "Beta study", "Alpha study"]);
    await userEvent.type(within(region).getByLabelText("Find in the library"), "gam");
    expect(titles()).toEqual(["Gamma study"]);
  });

  it("marks a paper whose pages were read by OCR (H13-11c)", async () => {
    const library = [
      { id: "p-1", title: "A scan", year: 1998, pages: 8, has_pdf: true, has_text: true, source: "upload", found_via: "upload", ocr_pages: [1, 2, 3] },
      { id: "p-2", title: "A text PDF", year: 2021, pages: 9, has_pdf: true, has_text: true, source: "upload", found_via: "upload", ocr_pages: [] },
    ];
    server({ status: { ...off("gather.upload", "not_started"), papers: 2 }, draft: null, library });
    await openGather();
    const table = await within(screen.getByRole("region", { name: "Your library" })).findByRole("table");
    expect(within(table).getByText("Read by OCR")).toHaveAttribute("title", "Some or all pages are scans, read by text recognition (OCR).");
    expect(within(table).getAllByText("Read")).toHaveLength(1);
  });

  it("uploads PDFs dropped on the library and leaves other files out", async () => {
    const project = {
      status: { ...off("gather.upload", "not_started"), papers: 1 },
      draft: null,
      library: [{ id: "p-1", title: "Kept", year: 2020, pages: 3, has_pdf: true, has_text: true, source: "upload", found_via: "upload" }] as unknown[],
    };
    const calls = server(project, {
      "PUT /projects/demo/files/new.pdf": {
        items: [{ file: "new.pdf", ok: true, paper_id: "p-2", title: "New one", duplicate: false, error: null }],
        library_size: 2,
        submitted: false,
        checkpoint: "gather.upload",
        status: "not_started",
      },
    });
    await openGather();
    const region = screen.getByRole("region", { name: "Your library" });
    await within(region).findByRole("table");
    const files = [new File(["%PDF-1"], "new.pdf", { type: "application/pdf" }), new File(["x"], "notes.txt", { type: "text/plain" })];
    fireEvent.drop(region, { dataTransfer: { files, types: ["Files"] } });
    expect(await screen.findByText("1 added")).toBeInTheDocument();
    expect(screen.getByText(/1 of the dropped files is not a PDF and was left out/)).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "PUT").map((c) => c.path)).toEqual(["/projects/demo/files/new.pdf?by=dana"]);
  });

  it("marks the papers without an abstract and can show only those", async () => {
    server({
      status: { ...off("gather.upload", "not_started"), papers: 2 },
      draft: { slug: "demo", checkpoint: "gather.upload" },
      library: [
        { id: "p-1", title: "Has one", has_pdf: true, has_text: true, has_abstract: true },
        { id: "p-2", title: "Lacks one", has_pdf: true, has_text: true, has_abstract: false },
      ],
    });
    await openGather();
    const table = await screen.findByRole("table");
    expect(within(table).getAllByText("No abstract")).toHaveLength(1);
    const only = screen.getByRole("button", { name: "1 without an abstract" });
    await userEvent.click(only);
    expect(only).toHaveAttribute("aria-pressed", "true");
    expect(within(table).queryByText("Has one")).not.toBeInTheDocument();
    expect(within(table).getByText("Lacks one")).toBeInTheDocument();
  });

  it("shows the whole library again once the last missing abstract is added with the filter on", async () => {
    const project = {
      status: { ...off("gather.upload", "not_started"), papers: 2 },
      draft: { slug: "demo", checkpoint: "gather.upload" },
      library: [
        { id: "p-1", title: "Has one", has_pdf: true, has_text: true, has_abstract: true },
        { id: "p-2", title: "Lacks one", has_pdf: true, has_text: true, has_abstract: false },
      ] as unknown[],
    };
    server(project);
    await openGather();
    const table = await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "1 without an abstract" }));
    expect(within(table).queryByText("Has one")).not.toBeInTheDocument();
    // the viewer saved the abstract of the last paper listed and told the library
    project.library = [
      { id: "p-1", title: "Has one", has_pdf: true, has_text: true, has_abstract: true },
      { id: "p-2", title: "Lacks one", has_pdf: true, has_text: true, has_abstract: true },
    ];
    act(() => {
      window.dispatchEvent(new Event("literate:paper-changed"));
    });
    expect(await screen.findByText("Has one")).toBeInTheDocument();
    expect(screen.getByText("Lacks one")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /without an abstract/ })).not.toBeInTheDocument();
    expect(screen.queryByText("No abstract")).not.toBeInTheDocument();
  });

  it("lets a read-only member upload nothing, dropped or chosen", async () => {
    const calls = server({
      status: { ...off("gather.upload", "not_started"), papers: 1 },
      draft: null,
      library: [{ id: "p-1", title: "Kept", year: 2020, pages: 3, has_pdf: true, has_text: true, source: "upload", found_via: "upload" }],
    });
    asReadOnlyMember();
    await openGather("rita");
    const region = screen.getByRole("region", { name: "Your library" });
    await within(region).findByRole("table");
    expect(within(region).getByLabelText("PDF files")).toBeDisabled();
    // the drag is not cancelled (a "none" dropEffect would stop the drop, and its reason, in a browser)
    const over = createEvent.dragOver(region, { dataTransfer: { types: ["Files"], dropEffect: "copy" } });
    fireEvent(region, over);
    expect(over.defaultPrevented).toBe(true);
    expect((over as DragEvent).dataTransfer?.dropEffect).toBe("copy");
    const dropped = createEvent.drop(region, { dataTransfer: { files: [new File(["%PDF-1"], "new.pdf", { type: "application/pdf" })], types: ["Files"] } });
    fireEvent(region, dropped);
    expect(dropped.defaultPrevented).toBe(true); // the browser does not open the PDF in place of the app
    expect(await screen.findByText("Your role in this review is read-only, so you cannot upload.")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "PUT")).toEqual([]);
  });

  it("lists the library without an upload once the review is past Gather", async () => {
    const calls = server({
      status: { ...off("filter", "not_started"), papers: 1 },
      draft: { slug: "demo", checkpoint: "filter" },
      library: [{ id: "p-1", title: "Kept paper", year: 2022, pages: 3, has_pdf: true, has_text: true, source: "upload", found_via: "upload" }],
    });
    await openGather();
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    const region = await screen.findByRole("region", { name: "Your library" });
    expect(await within(region).findByText("Kept paper")).toBeInTheDocument();
    expect(within(region).queryByLabelText("PDF files")).toBeNull();
    fireEvent.drop(region, { dataTransfer: { files: [new File(["%PDF-1"], "new.pdf", { type: "application/pdf" })], types: ["Files"] } });
    expect(await screen.findByText(/The library takes no more uploads/)).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "PUT")).toEqual([]);
  });

  it("approves the library and moves on to screening, with no search run", async () => {
    const project = {
      status: off("gather.upload", "not_started"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] } as unknown,
    };
    const calls = server(project, {
      "POST /projects/demo/checkpoints/gather.upload/submit": { summary: "1 paper in the library", status: "awaiting_review" },
      "POST /projects/demo/checkpoints/gather.upload/approve": { checkpoint: "filter", status: "not_started" },
    });
    await openGather();
    expect(await screen.findByText(/Approves the library of 1 paper with your name\s*, and moves on to screening/)).toBeInTheDocument();
    project.status = off("filter", "not_started");
    project.draft = { slug: "demo", checkpoint: "filter" };
    await userEvent.click(screen.getByRole("button", { name: /Next: screen the papers/ }));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/")).map((c) => c.path)).toEqual([
        "/projects/demo/checkpoints/gather.upload/submit",
        "/projects/demo/checkpoints/gather.upload/approve",
      ]),
    );
    expect(calls.some((c) => c.path.includes("gather.search"))).toBe(false);
    expect(screen.queryByRole("button", { name: /Next: search the databases/ })).not.toBeInTheDocument();
    // the person is taken on to the Filter page, not left on Gather (H9-1c)
    expect(await screen.findByRole("heading", { level: 1, name: "Filter papers" })).toBeInTheDocument();
  });

  it("leaves Next open with searching off even when the review has no model connection: it starts no run (#995)", async () => {
    server({
      status: off("gather.upload", "not_started"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    withoutModelConnection();
    await openGather();
    expect(await screen.findByText(OWN_MODEL_NEEDED)).toBeInTheDocument(); // the hold is in force
    const next = screen.getByRole("button", { name: /Next: screen the papers/ });
    expect(next).toBeEnabled();
    expect(next).not.toHaveAttribute("title");
  });

  it("stays on Gather with the error when the library's approval is refused (H9-1c)", async () => {
    const calls = server({
      status: off("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather();
    // the approve route is not answered here: the server's 404 stands in for a refusal
    await userEvent.click(await screen.findByRole("button", { name: /Next: screen the papers/ }));
    expect(await screen.findByText(/unexpected POST .*gather\.upload\/approve/)).toBeInTheDocument();
    expect(calls.some((c) => c.path.endsWith("/gather.upload/approve"))).toBe(true);
    expect(screen.getByRole("heading", { level: 1, name: "Gather papers" })).toBeInTheDocument();
  });

  it("offers Go to Filter beside Go back once the library is approved (H9-1c)", async () => {
    server({
      status: { ...off("filter", "not_started"), papers: 1 },
      draft: { slug: "demo", checkpoint: "filter" },
      library: [{ id: "p-1", title: "Kept paper", source: "upload", found_via: "upload" }],
    });
    await openGather();
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    expect(await screen.findByText(/was approved and went on to screening/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Go to Filter/ }));
    expect(await screen.findByRole("heading", { level: 1, name: "Filter papers" })).toBeInTheDocument();
  });

  it("says so at a search step left current and goes back to Upload", async () => {
    const calls = server(
      { status: off("gather.search", "drafting"), draft: { slug: "demo", checkpoint: "gather.search" } },
      { "POST /projects/demo/go-back": { checkpoint: "gather.upload", status: "awaiting_review" } },
    );
    await openGather();
    expect(await screen.findByText(/Go back to Upload below and approve the library\s+again/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Searching is switched off" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Resume drafting the queries/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Go back to Upload/ }));
    const confirm = screen.getByRole("group", { name: "Go back to Upload" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Go back to Upload" }));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/")).map((c) => [c.path, c.body])).toEqual([
        ["/projects/demo/go-back", { by: "dana", to: "gather.upload", note: "" }],
      ]),
    );
  });

  it("tells the person at Upload that approving moves on to screening", async () => {
    server({
      status: off("gather.upload", "awaiting_review"),
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather();
    expect(await screen.findByText(/to approve it with your name and move on to screening/)).toBeInTheDocument();
    // one way to approve the library: its own Next, not a second bar under the page (H14-4)
    expect(screen.getByRole("button", { name: /Next: screen the papers/ })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Your decision" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve the library" })).not.toBeInTheDocument();
  });

});

describe("Gather page and the server's config", () => {
  it("asks the server for its config once, through the page's shared request (#197)", async () => {
    const calls = server({ status: status("gather.search", "drafting"), draft: null });
    await loadServerConfig(); // another part of the page asked first
    const asked = () => calls.filter((c) => c.method === "GET" && c.path === "/config").length;
    expect(asked()).toBe(1);
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText(/OpenAlex/)).toBeInTheDocument(); // the databases line, drawn
    expect(asked()).toBe(1); // the Gather page used that answer, not a request of its own
  });
});
