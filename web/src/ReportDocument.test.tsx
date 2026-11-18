import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportDocument from "./ReportDocument";
import type { Citation } from "./api";

const TEXT = [
  "# Demo: literature review report",
  "",
  "**Review question.** How are &lt;b&gt;models&lt;/b&gt; evaluated?",
  "",
  "## Overview",
  "",
  "Benchmarks vary [ka; kb]. An unknown key [kz] stays as written.",
  "",
  "## Evidence",
  "",
  "### [ka] Alpha paper",
  "",
  '- Q1: LongBench (p. 3: "We introduce LongBench"; quote check: exact; agent)',
  "- Q2: not reported (person)",
  '- Q3: \\-0.3 dB (p. 4: "\\-0.3 dB drop, p&lt;0.05*"; quote check: fuzzy; agent)',
  "",
  "## References",
  "",
  "- [ka] Smith (2024). Alpha paper.",
].join("\n");

const CITATIONS: Citation[] = [
  { key: "ka", paper_id: "p-a", label: "Smith, 2024", title: "Alpha paper" },
  { key: "kb", paper_id: "p-b", label: "Lee & Wu, 2025", title: "Beta paper" },
];

function server() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (url === "/api/projects/demo/papers/p-a") return json({ id: "p-a", title: "Alpha paper", authors: ["Jane Smith"], has_pdf: false });
      return json({ detail: `unexpected ${url}` }, 404);
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

function show() {
  return render(<ReportDocument slug="demo" version={3} text={TEXT} citations={CITATIONS} />);
}

describe("ReportDocument", () => {
  it("renders the report as a document, with no Markdown marks and no HTML from the text", () => {
    server();
    show();
    const report = screen.getByRole("article", { name: "Report v3" });
    expect(within(report).getByRole("heading", { name: "Demo: literature review report" })).toBeInTheDocument();
    expect(within(report).getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(within(report).getByText("Review question.").tagName).toBe("STRONG");
    expect(within(report).getByText(/How are <b>models<\/b> evaluated\?/)).toBeInTheDocument(); // text, not bold
    const shown = report.cloneNode(true) as HTMLElement;
    shown.querySelectorAll("details").forEach((d) => d.remove()); // the folded parts and the source
    expect(shown.textContent).not.toMatch(/(^|\s)#|\*\*/);
  });

  it("links each known citation by its label; an unknown key stays as text", () => {
    server();
    show();
    expect(screen.getAllByRole("button", { name: "Smith, 2024" }).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Lee & Wu, 2025" })).toHaveAttribute("title", "Beta paper");
    expect(screen.getByText(/An unknown key \[kz\] stays as written/, { selector: "p" })).toBeInTheDocument();
  });

  it("opens a citation's evidence beside the report, and closes it with Escape", async () => {
    server();
    show();
    await userEvent.click(screen.getAllByRole("button", { name: "Smith, 2024" })[0]);
    const panel = screen.getByRole("complementary", { name: "Evidence from Smith, 2024" });
    expect(within(panel).getByRole("heading", { name: "Alpha paper" })).toBeInTheDocument();
    expect(within(panel).getByText(/We introduce LongBench/)).toBeInTheDocument();
    expect(within(panel).getByText("p. 3", { exact: false })).toBeInTheDocument();
    expect(within(panel).getByText("Exact")).toBeInTheDocument();
    expect(within(panel).getByText("Not reported")).toBeInTheDocument();
    expect(await within(panel).findByText("Jane Smith")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Open the paper" })).toBeEnabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("says when the report lists no answers for a cited paper, and closes with Close", async () => {
    server();
    show();
    await userEvent.click(screen.getByRole("button", { name: "Lee & Wu, 2025" }));
    const panel = screen.getByRole("complementary", { name: "Evidence from Lee & Wu, 2025" });
    expect(within(panel).getByText("The report lists no answers for this paper.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("folds the evidence and references", () => {
    server();
    show();
    const folded = screen.getByText("Evidence and references").closest("details");
    expect(folded).not.toHaveAttribute("open");
    expect(within(folded as HTMLElement).getByRole("heading", { name: "References" })).toBeInTheDocument();
    // the evidence is read as data: the quote shows as written, without render_report's escape
    expect(within(folded as HTMLElement).getByText("“-0.3 dB drop, p<0.05*”", { exact: false })).toBeInTheDocument();
    expect(folded).not.toHaveTextContent("\\-0.3");
  });
});
