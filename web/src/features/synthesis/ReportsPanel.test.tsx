import { readFileSync } from "node:fs";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportsPanel from "./ReportsPanel";
import type { ReportFile } from "../../api";

const NAMES = ["prisma.json", "prisma.md", "references.bib", "papers.csv", "screening.csv", "charting.csv", "search_strategy.md", "search_strategy.csv", "prisma_scr_checklist.md", "prisma_scr_checklist.csv", "methods.md", "availability.zip", "report.md"];

function files(written: boolean): ReportFile[] {
  return NAMES.map((name) => ({
    name,
    exists: written && name !== "report.md",
    bytes: written && name !== "report.md" ? 2048 : null,
    modified: written && name !== "report.md" ? "2026-11-02T10:00:00+00:00" : null,
  }));
}

/** A server whose files are written by POST /export; returns the calls made. */
function stub(exportStatus = 200) {
  const calls: string[] = [];
  let written = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      calls.push(`${method} ${url}`);
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      if (url === "/api/projects/demo/reports") return json({ files: files(written), report_version: null });
      if (url === "/api/projects/demo/export" && method === "POST") {
        if (exportStatus !== 200) return json({ detail: "disk full" }, exportStatus);
        written = true;
        return json({ files: NAMES.slice(0, 12).map((n) => `reports/${n}`) });
      }
      return json({ detail: `unexpected ${url}` }, 500);
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("ReportsPanel", () => {
  it("lists the files, exports them and links each written one to its download", async () => {
    const calls = stub();
    render(<ReportsPanel slug="demo" revision={0} />);
    expect(await screen.findByText("charting.csv")).toBeInTheDocument();
    expect(screen.getAllByText("not written yet")).toHaveLength(13);
    // not one row each in sight: one closed line counts them
    expect(screen.getByText(/^13 files not written yet/).closest("details")).not.toHaveAttribute("open");
    expect(screen.queryByRole("link")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Export now" }));
    const link = await screen.findByRole("link", { name: "screening.csv" });
    expect(link).toHaveAttribute("href", "/api/projects/demo/reports/screening.csv");
    expect(link).toHaveAttribute("download");
    expect(screen.getAllByRole("link")).toHaveLength(12);
    expect(screen.getAllByText("not written yet")).toHaveLength(1); // the report is not signed off
    expect(screen.getByText(/^1 file not written yet/)).toBeInTheDocument();
    expect(screen.getByText(/Charting table/)).toBeInTheDocument();
    expect(screen.getByText(/Search strategy appendix: every query/)).toBeInTheDocument();
    expect(screen.getByText(/Search strategy appendix as a table/)).toBeInTheDocument();
    expect(screen.getByText(/PRISMA-ScR checklist: what the project recorded/)).toBeInTheDocument();
    expect(calls).toEqual([
      "GET /api/projects/demo/reports",
      "POST /api/projects/demo/export",
      "GET /api/projects/demo/reports",
    ]);
  });

  it("shows why an export failed", async () => {
    stub(500);
    render(<ReportsPanel slug="demo" revision={0} />);
    await screen.findByText("charting.csv");
    await userEvent.click(screen.getByRole("button", { name: "Export now" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("disk full"));
  });
});

/** A server with every file written; GET of a file returns `contents[name]`, or a 404 detail. */
function serving(contents: Record<string, string>) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === "/api/projects/demo/reports") {
        return new Response(JSON.stringify({ files: files(true).map((f) => ({ ...f, exists: f.name !== "report.md" })), report_version: null }));
      }
      const name = decodeURIComponent(url.replace("/api/projects/demo/reports/", ""));
      if (name in contents) return new Response(contents[name]);
      return new Response(JSON.stringify({ detail: `${name} has not been written yet; export first` }), { status: 404 });
    }),
  );
}

describe("ReportsPanel viewer (H5-18)", () => {
  it("offers View on every written file but the zip, and none on a file not written yet", async () => {
    serving({});
    render(<ReportsPanel slug="demo" revision={0} />);
    await screen.findByText("charting.csv");
    const viewable = NAMES.filter((n) => n !== "availability.zip" && n !== "report.md");
    for (const name of viewable) expect(screen.getByRole("button", { name: `View ${name}` })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "View availability.zip" })).toBeNull();
    expect(screen.queryByRole("button", { name: "View report.md" })).toBeNull(); // not written yet
    expect(screen.getAllByRole("button", { name: /^View / })).toHaveLength(viewable.length);
  });

  it("closes the viewer when its file is no longer written, and keeps it closed when it is written again (#457)", async () => {
    // the list the server gives, changed between reloads; the open file's text is not the point
    let listed = files(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/projects/demo/reports") {
          return new Response(JSON.stringify({ files: listed, report_version: null }), { status: 200 });
        }
        return new Response("# Methods", { status: 200 });
      }),
    );
    const { rerender } = render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View methods.md" }));
    expect(await screen.findByRole("region", { name: "Viewing methods.md" })).toBeInTheDocument();
    // the file is gone from disk: the reloaded list shows it as not written
    listed = files(true).map((f) => (f.name === "methods.md" ? { ...f, exists: false, bytes: null, modified: null } : f));
    rerender(<ReportsPanel slug="demo" revision={1} />);
    await waitFor(() => expect(screen.queryByRole("region", { name: "Viewing methods.md" })).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "View methods.md" })).not.toBeInTheDocument();
    // written again: it is listed and can be viewed, but does not reopen by itself
    listed = files(true);
    rerender(<ReportsPanel slug="demo" revision={2} />);
    expect(await screen.findByRole("button", { name: "View methods.md" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /^Viewing / })).not.toBeInTheDocument();
    // another file's viewer is unaffected by a reload that still lists it
    await userEvent.click(screen.getByRole("button", { name: "View papers.csv" }));
    expect(await screen.findByRole("region", { name: "Viewing papers.csv" })).toBeInTheDocument();
    // this reload is seen to arrive (methods.md is gone again), and papers.csv, still listed, stays open
    listed = files(true).map((f) => (f.name === "methods.md" ? { ...f, exists: false, bytes: null, modified: null } : f));
    rerender(<ReportsPanel slug="demo" revision={3} />);
    await waitFor(() => expect(screen.queryByRole("button", { name: "View methods.md" })).not.toBeInTheDocument());
    expect(screen.getByRole("region", { name: "Viewing papers.csv" })).toBeInTheDocument();
  });

  it("shows a Markdown file's headings, lists, tables and code, and never its HTML", async () => {
    serving({
      "methods.md": [
        "# Methods",
        "",
        "Version [2](../protocol/q.yaml \"protocol.version\") <script>alert(1)</script>",
        "",
        "- one",
        "",
        "| runtime | USD |",
        "|---|---|",
        "| `openai` | 0.40 |",
        "",
        "```mermaid",
        "flowchart TD",
        "```",
      ].join("\n"),
    });
    const { container } = render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View methods.md" }));
    const view = await screen.findByRole("region", { name: "Viewing methods.md" });
    expect(await within(view).findByRole("heading", { name: "Methods" })).toBeInTheDocument();
    expect(within(view).getByRole("listitem")).toHaveTextContent("one");
    expect(within(view).getByRole("columnheader", { name: "runtime" })).toBeInTheDocument();
    expect(within(view).getByRole("cell", { name: "openai" }).querySelector("code")).not.toBeNull();
    expect(within(view).getByText("flowchart TD").tagName).toBe("PRE"); // a fence is code, not a paragraph
    expect(within(view).getByText(/<script>alert\(1\)<\/script>/)).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
    expect(within(view).getByText("2")).toHaveAttribute("title", "protocol.version");
    // the Download link stays, and View shows it is pressed (its name stays "View", WCAG 2.5.3)
    expect(within(view).getByRole("link", { name: "Download" })).toHaveAttribute("href", "/api/projects/demo/reports/methods.md");
    expect(within(view).getByRole("link", { name: "Download" })).toHaveAttribute("download");
    expect(screen.getByRole("button", { name: "View methods.md" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(within(view).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("region", { name: "Viewing methods.md" })).toBeNull();
  });

  it("shows a CSV file as a table with quoted commas, quotes and line breaks in their cells", async () => {
    serving({ "screening.csv": 'id,reason\np-1,"Off topic, ""clearly""\nsecond line"\np-2,fine\n' });
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View screening.csv" }));
    const view = await screen.findByRole("region", { name: "Viewing screening.csv" });
    const table = await within(view).findByRole("table");
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["id", "reason"]);
    const cells = within(table).getAllByRole("cell").map((td) => td.textContent);
    expect(cells).toEqual(["p-1", 'Off topic, "clearly"\nsecond line', "p-2", "fine"]);
    expect(within(view).getByText("2 rows")).toBeInTheDocument();
  });

  it("draws at most 500 rows of a CSV and says how many more the download holds", async () => {
    const rows = Array.from({ length: 503 }, (_, i) => `p-${i},x`).join("\n");
    serving({ "papers.csv": `id,title\n${rows}\n` });
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View papers.csv" }));
    const view = await screen.findByRole("region", { name: "Viewing papers.csv" });
    await within(view).findByRole("table");
    expect(within(view).getAllByRole("row")).toHaveLength(501); // the header and 500 rows
    expect(within(view).getByText("3 more rows are in the download.")).toBeInTheDocument();
  });

  it("indents JSON, and shows the error when a file fails to load", async () => {
    serving({ "prisma.json": '{"screened":12,"included":[1,2]}' });
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View prisma.json" }));
    const view = await screen.findByRole("region", { name: "Viewing prisma.json" });
    await waitFor(() => expect(view.querySelector("pre")?.textContent).toBe('{\n  "screened": 12,\n  "included": [\n    1,\n    2\n  ]\n}'));
    // one viewer at a time: opening another file replaces it
    await userEvent.click(screen.getByRole("button", { name: "View references.bib" }));
    const failed = await screen.findByRole("region", { name: "Viewing references.bib" });
    expect(screen.queryByRole("region", { name: "Viewing prisma.json" })).toBeNull();
    expect(await within(failed).findByRole("alert")).toHaveTextContent("references.bib has not been written yet; export first");
  });
});

/** A file the real exporter wrote (`tests/export/test_viewer_fixtures.py` keeps it current). */
const fixture = (name: string) => readFileSync(`../tests/fixtures/viewer/${name}`, "utf-8");

async function view(name: string) {
  render(<ReportsPanel slug="demo" revision={0} />);
  await userEvent.click(await screen.findByRole("button", { name: `View ${name}` }));
  return screen.findByRole("region", { name: `Viewing ${name}` });
}

describe("ReportsPanel viewer extras (H9-1b)", () => {
  it("draws the PRISMA flow of prisma.md: a box per node with its lines, an arrow per edge, and where each leads as text", async () => {
    serving({ "prisma.md": fixture("prisma.md") });
    const region = await view("prisma.md");
    const figure = await within(region).findByRole("figure", { name: "Flow diagram" });
    const boxes = [...figure.querySelectorAll("[data-node]")];
    expect(boxes).toHaveLength(10);
    const excluded = figure.querySelector('[data-node="exc"]')!;
    expect([...excluded.querySelectorAll("span")].map((s) => s.textContent)).toEqual(["Records excluded (n = 25)", "E1: 20", "E2: 5"]);
    await waitFor(() => expect(figure.querySelectorAll("svg > path")).toHaveLength(9));
    expect(figure.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    // the arrows as text, for a screen reader
    expect(figure.querySelector('[data-node="scr"] .visually-hidden')).toHaveTextContent(
      "Leads to: Records excluded (n = 25); Unsure (n = 2); Studies included (n = 13).",
    );
    expect(figure.querySelector('[data-node="nr"] .visually-hidden')).toBeNull(); // leads nowhere
    // the Mermaid text is not also shown, and the rest of the file still is
    expect(within(region).queryByText(/flowchart TD/)).toBeNull();
    expect(within(region).getByRole("heading", { name: "PRISMA flow" })).toBeInTheDocument();
    // the source is the Mermaid text, and switching back draws the diagram again
    await userEvent.click(within(region).getByRole("button", { name: "Show the source" }));
    expect(within(region).queryByRole("figure")).toBeNull();
    expect(region.querySelector("pre")?.textContent).toBe(fixture("prisma.md"));
    await userEvent.click(within(region).getByRole("button", { name: "Show the source" }));
    expect(within(region).getByRole("figure", { name: "Flow diagram" })).toBeInTheDocument();
  });

  it("draws the PRISMA 2020 flow in its two titled columns, with a person's text as text", async () => {
    serving({ "prisma.md": fixture("prisma_2020.md") });
    const region = await view("prisma.md");
    const figure = await within(region).findByRole("figure", { name: "Flow diagram" });
    expect(figure.querySelectorAll("[data-node]")).toHaveLength(19);
    await waitFor(() => expect(figure.querySelectorAll("svg > path")).toHaveLength(18));
    const titles = [...figure.querySelectorAll(".flow-group")];
    expect(titles.map((t) => t.textContent)).toEqual([
      "Identification of studies via databases and registers",
      "Identification of studies via other methods",
    ]);
    // each column's boxes are in its grid column; the included box runs across both
    const column = (id: string) => figure.querySelector<HTMLElement>(`[data-node="${id}"]`)!.closest<HTMLElement>(".flow-cell")!.style.gridColumn;
    // an exclusion is in the same cell as the box it leaves, in the half beside it
    const cell = figure.querySelector('[data-node="dr_ass"]')!.closest(".flow-cell")!;
    expect([...cell.querySelectorAll(".flow-beside [data-node]")].map((b) => b.getAttribute("data-node"))).toEqual(["dr_rx", "dr_un"]);
    expect(cell.querySelector('.flow-through [data-node="dr_ass"]')).not.toBeNull();
    expect(column("dr_scr")).toBe("1");
    expect(column("om_scr")).toBe("2");
    expect(column("inc")).toBe("1 / -1");
    expect(within(figure).getByText('Scopus "core" & <more>: 30')).toBeInTheDocument();
    expect(figure.querySelector("more")).toBeNull();
  });

  it("shows the source of a formatted file and switches back", async () => {
    const text = "# Methods\n\n- one **bold** point\n";
    serving({ "methods.md": text });
    const region = await view("methods.md");
    await within(region).findByRole("heading", { name: "Methods" });
    const source = within(region).getByRole("button", { name: "Show the source" });
    expect(source).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(source);
    expect(source).toHaveAttribute("aria-pressed", "true");
    expect(within(region).queryByRole("heading", { name: "Methods" })).toBeNull();
    expect(region.querySelector("pre")?.textContent).toBe(text);
    await userEvent.click(source);
    expect(within(region).getByRole("heading", { name: "Methods" })).toBeInTheDocument();
  });

  it("offers the source for JSON and CSV, and not for a file already shown as its text", async () => {
    serving({ "prisma.json": '{"a":1}', "papers.csv": "id\np-1\n", "references.bib": "notes, not BibTeX" });
    const json = await view("prisma.json");
    await waitFor(() => expect(json.querySelector("pre")?.textContent).toBe('{\n  "a": 1\n}'));
    await userEvent.click(within(json).getByRole("button", { name: "Show the source" }));
    expect(json.querySelector("pre")?.textContent).toBe('{"a":1}');
    await userEvent.click(screen.getByRole("button", { name: "View papers.csv" }));
    const csv = await screen.findByRole("region", { name: "Viewing papers.csv" });
    await within(csv).findByRole("table");
    await userEvent.click(within(csv).getByRole("button", { name: "Show the source" }));
    expect(csv.querySelector("pre")?.textContent).toBe("id\np-1\n");
    // a .bib file with nothing to read is its text, with no switch
    await userEvent.click(screen.getByRole("button", { name: "View references.bib" }));
    const bib = await screen.findByRole("region", { name: "Viewing references.bib" });
    await waitFor(() => expect(bib.querySelector("pre")?.textContent).toBe("notes, not BibTeX"));
    expect(within(bib).queryByRole("button", { name: "Show the source" })).toBeNull();
    expect(within(bib).queryByRole("list")).toBeNull();
  });

  it("shows references.bib as a list: title, authors, year, venue, key and a link", async () => {
    serving({ "references.bib": fixture("references.bib") });
    const region = await view("references.bib");
    const items = await within(region).findAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(region).getByText("3 references")).toBeInTheDocument();
    const [first, second, third] = items;
    expect(within(first).getByText(/^Costs & benefits of \{braces\}: 50% of \$10 at #1, a_b, x\^2, ~, and a \\ backslash$/)).toBeInTheDocument();
    expect(within(first).getByText("Ada Lovelace; Grace Hopper · 2021 · Journal of Tests")).toBeInTheDocument();
    expect(within(first).getByText("Lovelace2021Costsp1")).toBeInTheDocument();
    const doi = within(first).getByRole("link", { name: "doi:10.1000/j_t.2021(3)" });
    expect(doi).toHaveAttribute("href", "https://doi.org/10.1000/j_t.2021(3)");
    expect(doi).toHaveAttribute("rel", "noreferrer noopener");
    expect(within(first).getByText("Abstract").closest("details")).not.toHaveAttribute("open");
    expect(first.querySelector("details p")?.textContent).toBe("First line.\nSecond line, with a comma.");
    expect(within(second).getByRole("link", { name: "arXiv:2101.00001" })).toHaveAttribute("href", "https://arxiv.org/abs/2101.00001");
    // an entry with no fields shows its key, and no link
    expect(within(third).getAllByText("NODATEp3")).toHaveLength(2);
    expect(within(third).queryByRole("link")).toBeNull();
    expect(within(third).queryByText("Abstract")).toBeNull();
    // a .bib file shown as a list has its source too
    await userEvent.click(within(region).getByRole("button", { name: "Show the source" }));
    expect(within(region).queryByRole("list")).toBeNull();
    expect(region.querySelector("pre")?.textContent).toBe(fixture("references.bib"));
  });

  it("links a reference's URL only when it is http or https", async () => {
    serving({ "references.bib": "@misc{a,\n    title = {A},\n    url = {javascript:alert(1)}\n}\n\n@misc{b,\n    title = {B},\n    url = {https://example.org/b}\n}\n" });
    const region = await view("references.bib");
    const [a, b] = await within(region).findAllByRole("listitem");
    expect(within(a).queryByRole("link")).toBeNull();
    expect(within(b).getByRole("link", { name: "Open the page" })).toHaveAttribute("href", "https://example.org/b");
  });

  it("filters a CSV file's rows by any cell, ignoring case, and counts the matches", async () => {
    serving({ "screening.csv": "id,decision,reason\np-1,include,On topic\np-2,exclude,Off TOPIC\np-3,exclude,Not a trial\n" });
    const region = await view("screening.csv");
    await within(region).findByRole("table");
    expect(within(region).getByRole("status")).toHaveTextContent("3 rows");
    const box = within(region).getByRole("searchbox", { name: "Filter rows" });
    await userEvent.type(box, " topic ");
    expect(within(region).getByRole("status")).toHaveTextContent("2 of 3 rows match");
    expect(within(region).getAllByRole("row")).toHaveLength(3); // the header and two rows
    expect(within(region).queryByRole("cell", { name: "p-3" })).toBeNull();
    await userEvent.clear(box);
    await userEvent.type(box, "p-3");
    expect(within(region).getByRole("status")).toHaveTextContent("1 of 3 rows matches");
    await userEvent.clear(box);
    await userEvent.type(box, "zebra");
    expect(within(region).getByRole("status")).toHaveTextContent("0 of 3 rows match");
    expect(within(region).queryByRole("table")).toBeNull();
    await userEvent.clear(box);
    expect(within(region).getAllByRole("row")).toHaveLength(4);
  });

  it("applies the 500-row limit to the rows that match", async () => {
    const rows = Array.from({ length: 1100 }, (_, i) => `p-${i},${i % 2 ? "odd" : "even"}`).join("\n");
    serving({ "papers.csv": `id,kind\n${rows}\n` });
    const region = await view("papers.csv");
    await within(region).findByRole("table");
    const box = within(region).getByRole("searchbox", { name: "Filter rows" });
    await userEvent.type(box, "odd");
    expect(within(region).getByRole("status")).toHaveTextContent("550 of 1100 rows match");
    expect(within(region).getAllByRole("row")).toHaveLength(501);
    expect(within(region).getByText("50 more matching rows are in the download.")).toBeInTheDocument();
    // 1,100 rows are read and 500 drawn: slow on a busy machine, where the 5 s default has run out
  }, 20_000);
});
