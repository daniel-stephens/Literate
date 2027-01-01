import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { act, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import StageView from "../../StageView";
import type { ProjectStatus } from "../../api";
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

const SERVER = {
  runtimes: [],
  default_runtime: "openai",
  runtime_env: "LITERATE_RUNTIME",
  budget_usd: 25,
  budget_env: "LITERATE_BUDGET_USD",
  auto_approve: false,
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
  it("shows Upload, the library and the Search queries panel, and no search, snowball, databases line or pilot, even when the status says search: true (#1005)", async () => {
    const calls = server(
      {
        status: { ...status("gather.upload", "awaiting_review"), search: true },
        draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
      },
      { "GET /projects/demo/query-help": { databases: [], plan: null, not_run_here: "No query is run here.", can_write: true } },
    );
    await openGather();
    expect(await screen.findByRole("heading", { name: /^Upload/ })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Your library" })).toBeInTheDocument();
    const queries = await screen.findByRole("region", { name: "Search queries" });
    // the searches come first, then the upload of what they found (#1046)
    const upload = screen.getByRole("heading", { name: /^Upload/ });
    expect(queries.compareDocumentPosition(upload) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("button", { name: /Next: screen the papers/ })).toBeInTheDocument();
    expect(document.querySelector("ol.gather")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Search" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Snowball" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Searches can use/)).not.toBeInTheDocument();
    expect(screen.queryByText(/pilot/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Next: search the databases|Run the searches|Look up citations|Resume/ })).not.toBeInTheDocument();
    expect(calls.some((c) => c.path.includes("gather.search") || c.path.includes("gather.snowball"))).toBe(false);
  });

  it("shows what the library holds under the library (H13-8)", async () => {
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
    expect(await screen.findByText(/Drop your PDFs here, or use Add PDFs/)).toBeInTheDocument();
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
    const panel = screen.getByRole("region", { name: "Your library" });
    const row = (await within(panel).findByTitle("First paper")).closest("tr") as HTMLElement;
    expect(row).toHaveTextContent("New");
    expect(row).toHaveTextContent("2023");
    expect(panel).toHaveTextContent("1 paper");
    // the library's count (from the status) brings up Next
    expect(await screen.findByText(/Approves the library of 1 paper/)).toBeInTheDocument();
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
    // one way to approve, its own Next (H14-4), whatever an older server says about searching (#978, #1005)
    expect(screen.queryByRole("group", { name: "Your decision" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Next: screen the papers/ }));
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
    await userEvent.click(await screen.findByRole("button", { name: /Next: screen the papers/ }));
    expect(await screen.findByText(/unexpected POST \/projects\/demo\/checkpoints\/gather.upload\/submit/)).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST" && c.path.startsWith("/projects/")).map((c) => c.path)).toEqual([
      "/projects/demo/checkpoints/gather.upload/submit",
    ]);
  });

  it("offers a read-only member no Next", async () => {
    server({
      status: { ...status("gather.upload", "awaiting_review"), role: "read-only" },
      draft: { slug: "demo", checkpoint: "gather.upload", papers: [{ id: "p-1", title: "A" }] },
    });
    await openGather("rita");
    expect(await screen.findByRole("button", { name: /Next: screen the papers/ })).toBeDisabled();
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
    await screen.findByText(/Drop your PDFs here, or use Add PDFs/);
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
    expect(screen.getByText(/They are screened with the rest\s+of the library/)).toBeInTheDocument();
    expect(screen.queryByText(/searches|seed paper/)).toBeNull(); // no search is run or checked (#973)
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

describe("Gather page of a review stopped at an old search step (H2-16b)", () => {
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
    expect(screen.getByText(/Ask the agent for keywords and a query for each database under Search queries/)).toBeInTheDocument();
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

  it.each(["gather.search", "gather.snowball"])("says so at %s left current and goes back to Upload", async (step) => {
    const calls = server(
      { status: off(step, "drafting"), draft: { slug: "demo", checkpoint: step } },
      { "POST /projects/demo/go-back": { checkpoint: "gather.upload", status: "awaiting_review" } },
    );
    await openGather();
    expect(await screen.findByText(/Go back to Upload below and approve the library\s+again/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Go back to Upload" })).toBeInTheDocument();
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

  it.each(["gather.search", "gather.snowball"])("offers no approval at %s awaiting review: it would add papers nobody is shown (#1009)", async (step) => {
    server({ status: off(step, "awaiting_review"), draft: { slug: "demo", checkpoint: step } });
    await openGather();
    expect(await screen.findByRole("button", { name: /Go back to Upload/ })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Your decision" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Approve/ })).not.toBeInTheDocument();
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
