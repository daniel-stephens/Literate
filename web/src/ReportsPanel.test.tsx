import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportsPanel, { parseCsv } from "./ReportsPanel";
import type { ReportFile } from "./api";

const NAMES = ["prisma.json", "prisma.md", "references.bib", "papers.csv", "screening.csv", "charting.csv", "search_strategy.md", "search_strategy.csv", "prisma_scr_checklist.md", "prisma_scr_checklist.csv", "report.md"];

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
        return json({ files: NAMES.slice(0, 10).map((n) => `reports/${n}`) });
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
    expect(screen.getAllByText("not written yet")).toHaveLength(11);
    // not one row each in sight: one closed line counts them
    expect(screen.getByText(/^11 files not written yet/).closest("details")).not.toHaveAttribute("open");
    expect(screen.queryByRole("link")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Export now" }));
    const link = await screen.findByRole("link", { name: "Download screening.csv" });
    expect(link).toHaveAttribute("href", "/api/projects/demo/reports/screening.csv");
    expect(link).toHaveAttribute("download");
    expect(screen.getAllByRole("link")).toHaveLength(10);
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

describe("viewing a file before downloading it", () => {
  function serve(contents: Record<string, string>) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/projects/demo/reports") return new Response(JSON.stringify({ files: files(true), report_version: null }));
        const name = url.replace("/api/projects/demo/reports/", "");
        if (name in contents) return new Response(contents[name]);
        return new Response(JSON.stringify({ detail: "no such file" }), { status: 404 });
      }),
    );
  }

  it("shows a CSV as a table, with a download in the preview, and closes with Esc", async () => {
    serve({ "screening.csv": 'paper_id,decision,reason\r\np-1,include,"fits, ""clearly"""\r\np-2,exclude,"two\nlines"\r\n' });
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View screening.csv" }));
    const dialog = await screen.findByRole("dialog", { name: "screening.csv" });
    const table = await within(dialog).findByRole("table");
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Paper id", "Decision", "Reason"]);
    expect(within(table).getByText('fits, "clearly"')).toBeInTheDocument();
    expect(within(dialog).getByText("2 rows, 3 columns")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByRole("searchbox", { name: "Filter rows" }), "exclude");
    expect(within(dialog).getByText(/1 matching/)).toBeInTheDocument();
    expect(within(table).queryByText('fits, "clearly"')).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Show the source" }));
    expect(within(dialog).getByText(/paper_id,decision,reason/)).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Download" })).toHaveAttribute("href", "/api/projects/demo/reports/screening.csv");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("draws prisma.json as the PRISMA flow, Markdown with its tables and diagram, BibTeX as references", async () => {
    serve({
      "prisma.json": JSON.stringify({
        identification: { records_from_databases: 0, records_from_uploads: 9, records_from_citation_searching: 0, duplicates_removed: 0 },
        screening: { screened: 9, excluded: 1, unsure: 0, excluded_by_criterion: { manual: 1 } },
        inclusion: { included: 8, with_answers: 8, not_retrieved: 0 },
      }),
      "prisma.md": '# PRISMA flow\n\n```mermaid\nflowchart TD\n    up["Records uploaded (n = 9)"]\n    scr["Records screened (n = 9)"]\n    up --> scr\n```\n',
      "search_strategy.md": "# Search strategy\n\n## Deduplication\n\n| Records | n |\n|---|---|\n| Uploaded by hand | 9 |\n",
      "references.bib": "@misc{k1,\n  title = {WHODUNIT: A benchmark},\n  year = {2025},\n  eprint = {2502.07747},\n  archivePrefix = {arXiv}\n}\n",
    });
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View prisma.json" }));
    let dialog = await screen.findByRole("dialog", { name: "prisma.json" });
    const flow = await within(dialog).findByRole("figure", { name: "Flow diagram" });
    expect(within(flow).getByText("Studies included (n = 8)")).toBeInTheDocument();
    expect(within(dialog).getByRole("rowheader", { name: "Screening › Excluded" })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));

    await userEvent.click(screen.getByRole("button", { name: "View prisma.md" }));
    dialog = await screen.findByRole("dialog", { name: "prisma.md" });
    expect(await within(dialog).findByRole("heading", { name: "PRISMA flow" })).toBeInTheDocument();
    expect(within(within(dialog).getByRole("figure")).getByText("Records uploaded (n = 9)")).toBeInTheDocument();
    expect(within(dialog).queryByText(/flowchart TD/)).not.toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));

    await userEvent.click(screen.getByRole("button", { name: "View search_strategy.md" }));
    dialog = await screen.findByRole("dialog", { name: "search_strategy.md" });
    const table = await within(dialog).findByRole("table");
    expect(within(table).getByRole("cell", { name: "Uploaded by hand" })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));

    await userEvent.click(screen.getByRole("button", { name: "View references.bib" }));
    dialog = await screen.findByRole("dialog", { name: "references.bib" });
    expect(await within(dialog).findByText("WHODUNIT: A benchmark")).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Open" })).toHaveAttribute("href", "https://arxiv.org/abs/2502.07747");
  });

  it("says when a file cannot be read", async () => {
    serve({});
    render(<ReportsPanel slug="demo" revision={0} />);
    await userEvent.click(await screen.findByRole("button", { name: "View papers.csv" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("papers.csv could not be read (404)");
  });

  it("reads quoted fields, doubled quotes and line breaks in a CSV", () => {
    expect(parseCsv('a,b\n"x, y","say ""hi"""\n"1\n2",\n')).toEqual([
      ["a", "b"],
      ["x, y", 'say "hi"'],
      ["1\n2", ""],
    ]);
  });
});
