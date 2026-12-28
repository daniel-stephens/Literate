import { CanWrite } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ProjectStatus } from "../../api";
import GatherPage from "./GatherPage";
import ImportExport, { importSummary, readBase64 } from "./ImportExport";

const RUN = {
  run_id: "import-1",
  database: "Scopus",
  query: 'TITLE-ABS-KEY("large language model")',
  hits: 120,
  file: "scopus.ris",
  searched_on: "2026-11-02",
  platform: "Elsevier",
  limits: "2020-2026",
  filters: null,
  source_type: "database",
  records_in_file: 124,
};

const REPORT = {
  run_id: "import-2",
  file: "pubmed.nbib",
  records_in_file: 40,
  added: 31,
  duplicates: 9,
  within_file_duplicates: 2,
  enriched: 3,
  library_size: 151,
  submitted: false,
  checkpoint: "gather.upload",
  status: "drafting",
};

type Call = { method: string; path: string; body: unknown };

function server(
  imports: unknown[] = [RUN],
  post: { code: number; data: unknown } = { code: 200, data: REPORT },
  missing: unknown[] = [],
) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      const key = `${method} ${path}`;
      if (key === "GET /projects/demo/imports") return json({ imports, missing });
      if (key === "POST /projects/demo/imports") return json(post.data, post.code);
      if (key === "GET /projects/demo/papers") return json({ papers: [] });
      if (key === "GET /projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (key === "GET /config") return json({ runtimes: [], connectors: [], problems: [], search: false });
      return json({ detail: `unexpected ${key}` }, 404);
    }),
  );
  return calls;
}

const posted = (calls: Call[]) => calls.filter((c) => c.method === "POST" && c.path === "/projects/demo/imports");

async function fillRequired(file = new File(["TY  - JOUR\nER  - \n"], "pubmed.nbib")) {
  await userEvent.upload(screen.getByLabelText("Export file"), file);
  await userEvent.type(screen.getByRole("textbox", { name: "Source" }), "PubMed");
  await userEvent.type(screen.getByRole("textbox", { name: "Query, exactly as run" }), "llm AND agents");
  await userEvent.type(screen.getByLabelText("Date of the search"), "2026-11-20");
}

afterEach(() => vi.unstubAllGlobals());

describe("importing a database export (H8-2)", () => {
  it("is filled in with a search: its source and query, not a date or what was said of another", async () => {
    const calls = server();
    const props = { slug: "demo", person: "dana", canImport: true, onChanged: () => {} };
    const { rerender } = render(<ImportExport {...props} />);
    const form = await screen.findByRole("form", { name: "Import a database export" });
    await userEvent.type(within(form).getByLabelText("Source"), "PubMed");
    await userEvent.type(within(form).getByLabelText("Date of the search"), "2026-01-02");
    await userEvent.type(within(form).getByLabelText("Platform (optional)"), "Ovid");
    await userEvent.type(within(form).getByLabelText("Limits (optional)"), "2020-");
    await userEvent.type(within(form).getByLabelText("Filters (optional)"), "RCT");
    await userEvent.selectOptions(within(form).getByLabelText("Type of source (optional)"), "website");
    await userEvent.upload(within(form).getByLabelText("Export file"), new File(["x"], "pubmed.nbib"));
    const scopus = { source: "Scopus", query: 'TITLE-ABS-KEY("long document")' };
    rerender(<ImportExport {...props} search={scopus} />);
    expect(within(form).getByLabelText("Source")).toHaveValue("Scopus");
    expect(within(form).getByLabelText("Query, exactly as run")).toHaveValue(scopus.query);
    expect(within(form).getByLabelText("Type of source (optional)")).toHaveValue("database");
    for (const field of ["Date of the search", "Platform (optional)", "Limits (optional)", "Filters (optional)"])
      expect(within(form).getByLabelText(field)).toHaveValue("");
    const file = within(form).getByLabelText<HTMLInputElement>("Export file");
    expect(file).toHaveFocus();
    // the other search's file must not be imported under this one's name
    expect(file.files).toHaveLength(0);
    await userEvent.type(within(form).getByLabelText("Date of the search"), "2026-01-02");
    expect(within(form).getByRole("button", { name: "Import" })).toBeDisabled();
    // the person can change it, and a redraw does not undo that
    await userEvent.type(within(form).getByLabelText("Query, exactly as run"), " AND x");
    rerender(<ImportExport {...props} search={scopus} person="lee" />);
    expect(within(form).getByLabelText("Query, exactly as run")).toHaveValue(`${scopus.query} AND x`);
    // the same search picked again fills it in again
    rerender(<ImportExport {...props} search={{ ...scopus }} />);
    expect(within(form).getByLabelText("Query, exactly as run")).toHaveValue(scopus.query);
    expect(calls.filter((c) => c.method === "POST")).toEqual([]); // nothing is imported by it
  });

  it("fills in a search picked while an import is sent only once that import has ended", async () => {
    server();
    let end = () => {};
    const sent = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (init?.method === "POST") await new Promise<void>((resolve) => (end = resolve));
      return sent(url, init);
    });
    const props = { slug: "demo", person: "dana", canImport: true, onChanged: () => {} };
    const { rerender } = render(<ImportExport {...props} />);
    const form = await screen.findByRole("form", { name: "Import a database export" });
    await userEvent.upload(within(form).getByLabelText("Export file"), new File(["x"], "pubmed.nbib"));
    await userEvent.type(within(form).getByLabelText("Source"), "PubMed");
    await userEvent.type(within(form).getByLabelText("Query, exactly as run"), "llm");
    await userEvent.type(within(form).getByLabelText("Date of the search"), "2026-01-02");
    await userEvent.click(within(form).getByRole("button", { name: "Import" }));
    await within(form).findByRole("button", { name: "Importing…" });
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === "POST")).toBe(true));
    rerender(<ImportExport {...props} search={{ source: "Scopus", query: "long document" }} />);
    expect(within(form).getByLabelText("Source")).toHaveValue("PubMed");
    end();
    await waitFor(() => expect(within(form).getByLabelText("Source")).toHaveValue("Scopus"));
    expect(within(form).getByLabelText("Query, exactly as run")).toHaveValue("long document");
    expect(screen.getByText(/^Imported pubmed.nbib/)).toBeInTheDocument(); // what the import did is still said
  });

  it("needs the file, source, query and date before it imports", async () => {
    server();
    render(<ImportExport slug="demo" person="dana" canImport onChanged={() => {}} />);
    const button = screen.getByRole("button", { name: "Import" });
    expect(button).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox", { name: "Source" }), "Scopus");
    await userEvent.type(screen.getByRole("textbox", { name: "Query, exactly as run" }), "llm");
    await userEvent.type(screen.getByLabelText("Date of the search"), "2026-11-20");
    expect(button).toBeDisabled(); // everything but the file
    await userEvent.clear(screen.getByRole("textbox", { name: "Source" }));
    await userEvent.clear(screen.getByRole("textbox", { name: "Query, exactly as run" }));
    await userEvent.clear(screen.getByLabelText("Date of the search"));
    await userEvent.upload(screen.getByLabelText("Export file"), new File(["x"], "a.ris"));
    await userEvent.type(screen.getByRole("textbox", { name: "Source" }), "Scopus");
    await userEvent.type(screen.getByRole("textbox", { name: "Query, exactly as run" }), "llm");
    expect(button).toBeDisabled(); // no date yet
    await userEvent.type(screen.getByLabelText("Date of the search"), "2026-11-20");
    expect(button).toBeEnabled();
  });

  it("offers a read-only member no import", async () => {
    server();
    render(<CanWrite.Provider value={false}><ImportExport slug="demo" person="dana" canImport onChanged={() => {}} /></CanWrite.Provider>);
    await fillRequired();
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    expect(screen.getByText("Your role in this review is read-only, so you cannot import.")).toBeInTheDocument();
  });

  it("sends the file as base64 with the search details, and says what it did", async () => {
    const calls = server();
    const changed = vi.fn();
    render(<ImportExport slug="demo" person="dana" canImport onChanged={changed} />);
    await fillRequired();
    await userEvent.type(screen.getByRole("textbox", { name: "Platform (optional)" }), "NCBI");
    await userEvent.type(screen.getByRole("textbox", { name: "Limits (optional)" }), "2020-2026");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Type of source (optional)" }), "register");
    expect(screen.getByRole("button", { name: "Import" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(posted(calls)).toHaveLength(1));
    expect(posted(calls)[0].body).toEqual({
      by: "dana",
      file: "pubmed.nbib",
      content_base64: btoa("TY  - JOUR\nER  - \n"),
      source: "PubMed",
      query: "llm AND agents",
      searched_on: "2026-11-20",
      platform: "NCBI",
      limits: "2020-2026",
      filters: null,
      source_type: "register",
    });
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Imported pubmed.nbib: 40 records, 31 added to the library, 9 duplicates removed, 2 of them within the file.",
    );
    expect(changed).toHaveBeenCalled();
    // the list is read again after the import
    await waitFor(() => expect(calls.filter((c) => c.path === "/projects/demo/imports" && c.method === "GET")).toHaveLength(2));
  });

  it("shows the server's reason when an import is refused", async () => {
    server([], { code: 422, data: { detail: "pubmed.nbib was already imported (run import-1)" } });
    render(<ImportExport slug="demo" person="dana" canImport onChanged={() => {}} />);
    await fillRequired();
    await userEvent.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("pubmed.nbib was already imported (run import-1)");
  });

  it("lists past imports with their counts", async () => {
    server();
    render(<ImportExport slug="demo" person="dana" canImport={false} onChanged={() => {}} />);
    const table = await screen.findByRole("table", { name: "Imported searches" });
    const row = within(table).getAllByRole("row")[1];
    expect(row).toHaveTextContent("Scopus via Elsevier");
    expect(row).toHaveTextContent("2026-11-02");
    expect(row).toHaveTextContent('TITLE-ABS-KEY("large language model")');
    expect(row).toHaveTextContent("Limits: 2020-2026");
    expect(row).toHaveTextContent("scopus.ris");
    expect(row).toHaveTextContent("124");
    // past gather.upload there is no form, only the list
    expect(screen.queryByRole("form", { name: "Import a database export" })).not.toBeInTheDocument();
  });

  it("says when nothing was imported", async () => {
    server([]);
    render(<ImportExport slug="demo" person="dana" canImport onChanged={() => {}} />);
    expect(await screen.findByText("No export imported yet.")).toBeInTheDocument();
  });

  it("warns that an import reopens an Upload awaiting approval", async () => {
    server([]);
    render(<ImportExport slug="demo" person="dana" canImport reopens onChanged={() => {}} />);
    expect(screen.getByText(/importing reopens it for review/)).toBeInTheDocument();
  });

  it("says when the list cannot be read", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "no such project" }), { status: 404 })));
    render(<ImportExport slug="demo" person="dana" canImport onChanged={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not list the imports: no such project");
  });

  it("lists an import whose record cannot be read", async () => {
    server([RUN], undefined, [{ run_id: "import-9", reason: "searches/import-9.json is missing" }]);
    render(<ImportExport slug="demo" person="dana" canImport onChanged={() => {}} />);
    expect(await screen.findByText("Import import-9 cannot be read: searches/import-9.json is missing")).toBeInTheDocument();
  });

  it("is on the Gather page at Upload", async () => {
    server([]);
    const status = {
      slug: "demo",
      name: "Demo",
      review_type: "systematic",
      settings_bundle: "systematic",
      protocol_version: 1,
      checkpoint: "gather.upload",
      status: "drafting",
      done: false,
      papers: 0,
      decisions: 0,
      answers: 0,
      spent_usd: 0,
      send_back_notes: [],
      search: false,
    } as ProjectStatus;
    render(
      <GatherPage
        slug="demo"
        person="dana"
        status={status}
        draft={null}
        onChanged={() => {}}
        onConfigure={() => {}}
        onWentBack={() => {}}
      />,
    );
    expect(await screen.findByRole("form", { name: "Import a database export" })).toBeInTheDocument();
  });
});

describe("import helpers", () => {
  it("reads a file as plain base64", async () => {
    expect(await readBase64(new Blob(["héllo"]))).toBe(btoa(String.fromCharCode(...new TextEncoder().encode("héllo"))));
  });

  it("summarises an import without a within-file clause when there was none", () => {
    expect(importSummary({ ...REPORT, records_in_file: 1, added: 1, duplicates: 0, within_file_duplicates: 0 })).toBe(
      "Imported pubmed.nbib: 1 record, 1 added to the library, 0 duplicates removed.",
    );
  });
});
