import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import PaperViewer from "./PaperViewer";
import type { Paper } from "./api";

const UPLOAD: Paper = { id: "p-1", title: "An uploaded paper", year: 2025, has_pdf: true, has_text: true, pages: 12, found_via: "upload", source: "upload" };
const RECORD: Paper = {
  id: "openalex-W1",
  title: "A record from OpenAlex",
  authors: ["A. One", "B. Two", "C. Three", "D. Four"],
  year: 2024,
  venue: "ACL",
  doi: "10.1/x",
  abstract: "What the database said.",
  source: "openalex",
  url: "https://openalex.org/W1",
  pdf_url: "https://example.org/w1.pdf",
};

function stub(routes: Record<string, unknown>) {
  const fetchMock = vi.fn(async (url: string) => {
    const path = url.replace(/^\/api/, "");
    if (path in routes) return new Response(JSON.stringify(routes[path]), { status: 200 });
    return new Response(JSON.stringify({ detail: `no ${path}` }), { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("PaperViewer", () => {
  it("shows an uploaded PDF and jumps to a page", async () => {
    stub({ "/projects/demo/papers/p-1": { ...UPLOAD, abstract: "Uploaded abstract." } });
    render(<PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => {}} />);
    const frame = screen.getByTitle("PDF of An uploaded paper");
    expect(frame).toHaveAttribute("src", "/api/projects/demo/papers/p-1/pdf#page=1");
    expect(screen.getByText("of 12")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Page"));
    await userEvent.type(screen.getByLabelText("Page"), "3{Enter}");
    expect(screen.getByTitle("PDF of An uploaded paper")).toHaveAttribute("src", "/api/projects/demo/papers/p-1/pdf#page=3");
    await userEvent.clear(screen.getByLabelText("Page"));
    await userEvent.type(screen.getByLabelText("Page"), "99{Enter}"); // past the end: the last page
    expect(screen.getByTitle("PDF of An uploaded paper")).toHaveAttribute("src", "/api/projects/demo/papers/p-1/pdf#page=12");
    expect(screen.getByLabelText("Page")).toHaveValue(12);
  });

  it("shows the text of each page", async () => {
    stub({
      "/projects/demo/papers/p-1": UPLOAD,
      "/projects/demo/papers/p-1/pages": { pages: [{ page: 1, text: "First page words." }, { page: 2, text: "Second." }] },
    });
    render(<PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => {}} />);
    await userEvent.click(screen.getByRole("tab", { name: "Text" }));
    expect(await screen.findByText("First page words.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Page 2" })).toBeInTheDocument();
  });

  it("shows a database record's details and links, with no PDF tab", async () => {
    const fetchMock = stub({});
    render(<PaperViewer slug="demo" paper={RECORD} inLibrary={false} onClose={() => {}} />);
    expect(screen.queryByRole("tab", { name: "PDF" })).not.toBeInTheDocument();
    expect(screen.getByText("What the database said.")).toBeInTheDocument();
    expect(screen.getByText(/A\. One, B\. Two, C\. Three et al\. · 2024 · ACL · OpenAlex/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "DOI 10.1/x" })).toHaveAttribute("href", "https://doi.org/10.1/x");
    expect(screen.getByRole("link", { name: "Open-access PDF" })).toHaveAttribute("href", "https://example.org/w1.pdf");
    expect(screen.getByText(/It has no PDF in Literate/)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled(); // not in the library: nothing to fetch
  });

  it("loads a library paper's whole record", async () => {
    stub({ "/projects/demo/papers/openalex-W1": { ...RECORD, abstract: "The full abstract." } });
    render(<PaperViewer slug="demo" paper={{ id: "openalex-W1", title: RECORD.title }} inLibrary onClose={() => {}} />);
    expect(await screen.findByText("The full abstract.")).toBeInTheDocument();
  });

  it("leaves the PDF tab when the whole record has no PDF", async () => {
    stub({ "/projects/demo/papers/openalex-W1": { ...RECORD, has_pdf: false } });
    render(<PaperViewer slug="demo" paper={{ id: "openalex-W1", title: RECORD.title, has_pdf: true }} inLibrary onClose={() => {}} />);
    expect(await screen.findByText("What the database said.")).toBeInTheDocument();
    expect(screen.queryByTitle(/PDF of/)).not.toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "PDF" })).not.toBeInTheDocument();
  });

  it("closes on Escape and on the Close button", async () => {
    stub({});
    const onClose = vi.fn();
    render(<PaperViewer slug="demo" paper={RECORD} inLibrary={false} onClose={onClose} />);
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(2));
  });
});
