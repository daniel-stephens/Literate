import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportDocument from "./ReportDocument";
import type { Citation } from "../../api";

const TEXT = [
  "# Demo: literature review report",
  "",
  "**Review question.** How are &lt;b&gt;models&lt;/b&gt; evaluated?",
  "",
  "## Overview",
  "",
  "Benchmarks vary [ka; kb]. An unknown key [kz] stays as written. Mixed [kb; kz].",
  "",
  "## Evidence",
  "",
  "### [ks] &lt;script&gt;alert(1)&lt;/script&gt; paper",
  "",
  "- Q1: no answer",
  "",
  "### [ka] Alpha paper",
  "",
  '- Q1: LongBench (p. 3: "We introduce LongBench"; quote check: exact; agent)',
  "- Q2: not reported (person)",
  '- Q3: \\-0.3 dB (p. 4: "\\-0.3 dB drop, p&lt;0.05*"; quote check: fuzzy; agent)',
  '- Q4: QA (p. 5: "Tasks are question answering"; quote check: no_text; agent)',
  "",
  "## References",
  "",
  "- [ka] Smith (2024). Alpha paper.",
  "- [ks] Script (2024). &lt;script&gt;alert(1)&lt;/script&gt; paper.",
].join("\n");

const CITATIONS: Citation[] = [
  { key: "ka", paper_id: "p-a", label: "Smith, 2024", title: "Alpha paper" },
  { key: "kb", paper_id: "p-b", label: "Lee & Wu, 2025", title: "Beta paper" },
  { key: "ks", paper_id: "p-s", label: "Script, 2024", title: "<script>alert(1)</script> paper" },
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
    expect(screen.getAllByRole("button", { name: "Lee & Wu, 2025" })[0]).toHaveAttribute("title", "Beta paper");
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
    // the report's own check (H13-10) can also say the paper has no text to look in
    expect(within(panel).getByText("No text to check")).toHaveClass("qc", "no_text");
    expect(within(panel).getByText("Not reported")).toBeInTheDocument();
    expect(await within(panel).findByText("Jane Smith")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Open the paper" })).toBeEnabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("brings the citation that was pressed into view once its evidence is open (#726)", async () => {
    server();
    const scrolled: { element: Element; options: unknown }[] = [];
    Element.prototype.scrollIntoView = function (this: Element, options?: unknown) {
      scrolled.push({ element: this, options });
    };
    try {
      show();
      const pressed = screen.getAllByRole("button", { name: "Smith, 2024" })[1]; // not the first of its key
      await userEvent.click(pressed);
      expect(screen.getByRole("complementary", { name: "Evidence from Smith, 2024" })).toBeInTheDocument();
      // "nearest": no movement when it is already clear; the stacked layout's scroll margin does the rest
      expect(scrolled).toEqual([{ element: pressed, options: { block: "nearest" } }]);
      await userEvent.keyboard("{Escape}");
      expect(scrolled).toHaveLength(1); // closing moves nothing
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("says when the report lists no answers for a cited paper, and closes with Close", async () => {
    server();
    show();
    await userEvent.click(screen.getAllByRole("button", { name: "Lee & Wu, 2025" })[0]);
    const panel = screen.getByRole("complementary", { name: "Evidence from Lee & Wu, 2025" });
    expect(within(panel).getByText("The report lists no answers for this paper.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("links the known key in a mixed group and prints the unknown one as written", () => {
    server();
    show();
    const mixed = screen.getByText(/Mixed/, { selector: "p" });
    // [ka; kb] then [kb; kz]: three links, and kz as written
    expect(within(mixed).getAllByRole("button").map((b) => b.textContent)).toEqual(["Smith, 2024", "Lee & Wu, 2025", "Lee & Wu, 2025"]);
    expect(mixed).toHaveTextContent("Mixed Lee & Wu, 2025; [kz].");
  });

  it("opens the paper in the viewer; Escape closes the viewer first, then the panel", async () => {
    server();
    show();
    await userEvent.click(screen.getAllByRole("button", { name: "Smith, 2024" })[0]);
    const panel = screen.getByRole("complementary", { name: "Evidence from Smith, 2024" });
    const openPaper = within(panel).getByRole("button", { name: "Open the paper" });
    await waitFor(() => expect(openPaper).toBeEnabled());
    await userEvent.click(openPaper);
    const viewer = await screen.findByRole("dialog", { name: "Alpha paper" });
    expect(panel.contains(viewer)).toBe(false); // on <body>, not under the sticky panel
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("complementary")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("keeps the panel open on an Escape typed in a field", async () => {
    server();
    render(
      <>
        <input aria-label="Note for the agent" />
        <ReportDocument slug="demo" version={3} text={TEXT} citations={CITATIONS} />
      </>,
    );
    await userEvent.click(screen.getAllByRole("button", { name: "Smith, 2024" })[0]);
    await userEvent.click(screen.getByRole("textbox", { name: "Note for the agent" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("complementary")).toBeInTheDocument();
  });

  it("shows a <script> in a paper title as text, in the references and the panel", async () => {
    server();
    const { container } = show();
    const references = screen.getByRole("heading", { name: /^References/ }).closest("details") as HTMLElement;
    expect(references).toHaveTextContent("<script>alert(1)</script> paper");
    await userEvent.click(within(references).getByRole("button", { name: "Script, 2024" }));
    const panel = screen.getByRole("complementary", { name: "Evidence from Script, 2024" });
    expect(within(panel).getByRole("heading", { name: "<script>alert(1)</script> paper" })).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
  });

  it("folds each question but keeps the methods and overview open", () => {
    server();
    render(
      <ReportDocument
        slug="demo"
        version={1}
        text={["# R", "", "## Methods", "", "Papers screened: 4.", "", "## Overview", "", "Short answer.", "", "## RQ1. Why?", "", "Long findings."].join("\n")}
        citations={[]}
      />,
    );
    expect(screen.getByText("Papers screened: 4.")).toBeVisible();
    expect(screen.getByText("Short answer.")).toBeVisible();
    const question = screen.getByRole("heading", { name: "RQ1. Why?" }).closest("details");
    expect(question).not.toHaveAttribute("open");
    expect(question).toHaveTextContent("Long findings.");
  });

  it("lists the sections beside the report; choosing one opens it and moves there (#1032)", async () => {
    render(<ReportDocument slug="demo" version={1} text={TEXT} citations={CITATIONS} />);
    const contents = screen.getByRole("navigation", { name: "In this report" });
    const report = screen.getByRole("article", { name: "Report v1" });
    const names = within(contents).getAllByRole("button").map((b) => b.textContent);
    expect(names).toEqual(within(report).getAllByText((_, el) => el?.matches("[data-section]") ?? false).map((h) => h.textContent));
    const references = names.find((n) => n?.startsWith("References"))!;
    await userEvent.click(within(contents).getByRole("button", { name: references }));
    const summary = document.activeElement as HTMLElement;
    expect(summary).toHaveTextContent(references);
    expect(summary.closest("details")).toHaveAttribute("open");
  });

  it("draws the summary of findings as a table, with its citations linked (#1034)", () => {
    const table = "## Summary of findings\n\n| Outcome | Finding |\n|---|---|\n| O1. Accuracy | &lt;i&gt;Falls&lt;/i&gt; [ka] |";
    render(<ReportDocument slug="demo" version={3} text={`# Demo\n\n${table}`} citations={CITATIONS} />);
    const drawn = screen.getByRole("table", { hidden: true }); // its section is folded
    expect(within(drawn).getAllByRole("columnheader", { hidden: true }).map((h) => h.textContent)).toEqual(["Outcome", "Finding"]);
    expect(within(drawn).getAllByRole("cell", { hidden: true })[1]).toHaveTextContent("<i>Falls</i> Smith, 2024");
    expect(within(drawn).getByRole("button", { name: "Smith, 2024", hidden: true })).toBeInTheDocument();
    expect(screen.getByRole("article")).not.toHaveTextContent(/\||---/);
  });

  it("shows the references, and leaves each paper's evidence to its citation", async () => {
    server();
    show();
    // the overview reads at once; the references are one line with their count, folded
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    const references = screen.getByRole("heading", { name: "References (2)" }).closest("details");
    expect(references).not.toHaveAttribute("open");
    // the long evidence section and the markdown source are not on the page
    expect(screen.queryByRole("heading", { name: "Evidence" })).toBeNull();
    expect(screen.queryByText("Markdown source")).toBeNull();
    expect(screen.queryByText("We introduce LongBench", { exact: false })).toBeNull();
    // the evidence is still read as data: the quote shows as written, without render_report's escape
    await userEvent.click(screen.getAllByRole("button", { name: "Smith, 2024" })[0]);
    const panel = screen.getByRole("complementary", { name: "Evidence from Smith, 2024" });
    expect(within(panel).getByText("“-0.3 dB drop, p<0.05*”", { exact: false })).toBeInTheDocument();
    expect(panel).not.toHaveTextContent("\\-0.3");
  });
});
