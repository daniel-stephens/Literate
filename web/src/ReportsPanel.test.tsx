import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportsPanel from "./ReportsPanel";
import type { ReportFile } from "./api";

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
    const link = await screen.findByRole("link", { name: "screening.csv" });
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
