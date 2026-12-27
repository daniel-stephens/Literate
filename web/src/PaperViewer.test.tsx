import { CanWrite, Held } from "./access";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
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
  it("says when the PDF's text could not be read well, with why (H13-11)", async () => {
    stub({ "/projects/demo/papers/p-1": { ...UPLOAD, abstract: "An abstract." } });
    const problems = ["3 pages have no text out of 12: they may be scanned images.", "40% of the words hold characters the PDF does not describe (a font without a character map)."];
    const { unmount } = render(<PaperViewer slug="demo" paper={{ ...UPLOAD, text_problems: problems }} inLibrary onClose={() => {}} />);
    const note = screen.getByRole("region", { name: "Text problems" });
    expect(note).toHaveTextContent("The text of this PDF could not be read well.");
    expect(note).toHaveTextContent("check this paper's decisions and answers yourself");
    expect([...note.querySelectorAll("li")].map((li) => li.textContent)).toEqual(problems);
    unmount();
    // a paper that read well, or a server from before the check: no note
    for (const paper of [{ ...UPLOAD, text_problems: [] }, UPLOAD]) {
      const viewer = render(<PaperViewer slug="demo" paper={paper} inLibrary onClose={() => {}} />);
      expect(screen.queryByRole("region", { name: "Text problems" })).toBeNull();
      viewer.unmount();
    }
  });

  it("says which pages were read by OCR (H13-11c)", () => {
    stub({ "/projects/demo/papers/p-1": UPLOAD });
    const view = (ocr_pages?: number[]) => render(<PaperViewer slug="demo" paper={{ ...UPLOAD, ocr_pages }} inLibrary onClose={() => {}} />);
    const some = view([7, 2, 3, 4, 9, 10]);
    const note = screen.getByRole("region", { name: "Text recognition" });
    expect(note).toHaveTextContent("Pages 2–4, 7, 9 and 10 of this PDF are scans, read by text recognition (OCR).");
    expect(note).toHaveTextContent("check quotes from those pages against the PDF");
    some.unmount();
    const one = view([5]);
    expect(screen.getByRole("region", { name: "Text recognition" })).toHaveTextContent("Page 5 of this PDF is a scan, read by text recognition (OCR). That text can differ from the page by a character or a word, so check quotes from that page against the PDF.");
    one.unmount();
    const all = view(Array.from({ length: 12 }, (_, i) => i + 1));
    expect(screen.getByRole("region", { name: "Text recognition" })).toHaveTextContent("Every page of this PDF is a scan, read by text recognition (OCR).");
    all.unmount();
    for (const pages of [[], undefined]) {
      const none = view(pages);
      expect(screen.queryByRole("region", { name: "Text recognition" })).toBeNull();
      none.unmount();
    }
  });

  it("keeps Tab inside the viewer and gives focus back to what opened it (#762)", async () => {
    function Opener() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open the paper
          </button>
          {open && <PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => setOpen(false)} />}
        </>
      );
    }
    render(<Opener />);
    await userEvent.click(screen.getByRole("button", { name: "Open the paper" }));
    const viewer = screen.getByRole("dialog", { name: UPLOAD.title });
    // Tab, then Shift+Tab, further than the viewer has controls: focus never reaches the page behind
    for (const shift of [false, true]) {
      for (let press = 0; press < 15; press += 1) {
        await userEvent.tab({ shift });
        expect(viewer).toContainElement(document.activeElement as HTMLElement);
      }
    }
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open the paper" })).toHaveFocus();
  });

  it("leaves Tab to the browser before the PDF, and turns focus round at the viewer's ends (#762)", async () => {
    render(
      <>
        <button type="button">Behind</button>
        <PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => {}} />
      </>,
    );
    const viewer = screen.getByRole("dialog", { name: UPLOAD.title });
    const frame = screen.getByTitle(`PDF of ${UPLOAD.title}`);
    // On the Page field, the stop before the frame, Tab is not taken over: the browser moves into
    // the PDF (jsdom has no frames to move into; web/e2e/scoping.e2e.ts checks the move itself).
    screen.getByLabelText("Page").focus();
    const tab = new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true });
    screen.getByLabelText("Page").dispatchEvent(tab);
    expect(tab.defaultPrevented).toBe(false);
    // Shift+Tab from the first control goes to the last stop, which is the PDF
    screen.getByRole("button", { name: "Close" }).focus();
    await userEvent.tab({ shift: true });
    expect(frame).toHaveFocus();
    // Tab out of the frame is the browser's own move and lands on the viewer's end: back to the start
    const [start, end] = [...viewer.querySelectorAll<HTMLElement>("[data-tab-edge]")];
    expect(viewer.firstElementChild).toBe(start);
    expect(viewer.lastElementChild).toBe(end);
    end.focus();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    start.focus();
    expect(frame).toHaveFocus();
    expect(screen.getByRole("button", { name: "Behind" })).not.toHaveFocus();
  });

  it("puts focus in the new page's PDF when a page number is typed and Tab pressed (#813)", async () => {
    render(<PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => {}} />);
    const field = screen.getByLabelText("Page");
    const before = screen.getByTitle(`PDF of ${UPLOAD.title}`);
    await userEvent.clear(field);
    await userEvent.type(field, "2");
    await userEvent.tab();
    const after = screen.getByTitle(`PDF of ${UPLOAD.title}`);
    expect(after).not.toBe(before); // a new frame, at the new page
    expect(after.getAttribute("src")).toMatch(/#page=2$/);
    expect(after).toHaveFocus();
    // the same page again: nothing is replaced, and Tab is left to the browser
    field.focus();
    const tab = new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true });
    field.dispatchEvent(tab);
    expect(tab.defaultPrevented).toBe(false);
  });

  it("makes the scrolling text a stop of its own on the Text tab (#762)", async () => {
    render(<PaperViewer slug="demo" paper={UPLOAD} inLibrary onClose={() => {}} />);
    const viewer = screen.getByRole("dialog", { name: UPLOAD.title });
    expect(screen.queryByRole("region", { name: `Text of ${UPLOAD.title}` })).not.toBeInTheDocument(); // the PDF tab
    await userEvent.click(screen.getByRole("tab", { name: "Text" }));
    const text = screen.getByRole("region", { name: `Text of ${UPLOAD.title}` });
    expect(text).toHaveAttribute("tabindex", "0");
    // Tab reaches it, and never leaves the viewer on the way
    let reached = false;
    for (let press = 0; press < 12 && !reached; press += 1) {
      await userEvent.tab();
      expect(viewer).toContainElement(document.activeElement as HTMLElement);
      reached = document.activeElement === text;
    }
    expect(reached).toBe(true);
    // the Details tab scrolls too (a long abstract, no control under it)
    await userEvent.click(screen.getByRole("tab", { name: "Details" }));
    expect(screen.getByRole("region", { name: `Details of ${UPLOAD.title}` })).toHaveAttribute("tabindex", "0");
  });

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

describe("PaperViewer: typing in a missing abstract", () => {
  const BARE: Paper = { id: "p-2", title: "A paper with no abstract", has_pdf: false, has_abstract: false };

  it("holds the save back while a job runs, and says why (#953)", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(BARE))));
    render(
      <Held.Provider value="The agent is still writing the draft.">
        <PaperViewer slug="demo" paper={BARE} inLibrary onClose={() => {}} person="dana" />
      </Held.Provider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Add the abstract" }));
    await userEvent.type(screen.getByLabelText("Abstract"), "We study agents.");
    expect(screen.getByRole("button", { name: "Save the abstract" })).toBeDisabled();
    expect(screen.getByText("The agent is still writing the draft. You can save once it has finished.")).toBeInTheDocument();
  });

  it("adds the abstract with the person's name and tells the library", async () => {
    const calls: { method: string; path: string; body: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = url.replace(/^\/api/, "");
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ method, path, body });
        if (method === "PUT") return new Response(JSON.stringify({ ...BARE, abstract: "We study agents.", has_abstract: true }));
        return new Response(JSON.stringify(BARE));
      }),
    );
    const changed = vi.fn();
    window.addEventListener("literate:paper-changed", changed);
    render(<PaperViewer slug="demo" paper={BARE} inLibrary onClose={() => {}} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add the abstract" }));
    const save = screen.getByRole("button", { name: "Save the abstract" });
    expect(save).toBeDisabled(); // nothing typed yet
    await userEvent.type(screen.getByLabelText("Abstract"), "We study agents.");
    await userEvent.click(save);
    expect(await screen.findByText("We study agents.")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "PUT")).toEqual([
      { method: "PUT", path: "/projects/demo/papers/p-2/abstract", body: { by: "dana", text: "We study agents." } },
    ]);
    expect(changed).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    window.removeEventListener("literate:paper-changed", changed);
  });

  it("edits an existing abstract and shows an error when saving fails", async () => {
    const existing: Paper = { ...BARE, abstract: "Old abstract.", has_abstract: true };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "PUT") return new Response(JSON.stringify({ detail: "the abstract must not be blank" }), { status: 422 });
        return new Response(JSON.stringify(existing));
      }),
    );
    render(<PaperViewer slug="demo" paper={existing} inLibrary onClose={() => {}} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const box = screen.getByLabelText("Abstract");
    expect(box).toHaveValue("Old abstract.");
    await userEvent.clear(box);
    await userEvent.type(box, "Corrected.");
    await userEvent.click(screen.getByRole("button", { name: "Save the abstract" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("the abstract must not be blank");
    expect(box).toHaveValue("Corrected."); // the failed save keeps what was typed
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByText("Old abstract.")).toBeInTheDocument();
  });

  it("does not offer to add an abstract the paper already has while its record has not loaded", async () => {
    stub({}); // the whole record never arrives
    render(<PaperViewer slug="demo" paper={{ ...BARE, has_abstract: true }} inLibrary onClose={() => {}} person="dana" />);
    expect(await screen.findByText("The abstract could not be loaded.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the abstract" })).not.toBeInTheDocument();
  });

  it("keeps the viewer open on Escape or a click outside while an abstract is being typed", async () => {
    stub({ "/projects/demo/papers/p-2": BARE });
    const onClose = vi.fn();
    const { container } = render(<PaperViewer slug="demo" paper={BARE} inLibrary onClose={onClose} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add the abstract" }));
    await userEvent.type(screen.getByLabelText("Abstract"), "Half an abstract");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(container.querySelector(".viewer-backdrop")!);
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Abstract")).toHaveValue("Half an abstract");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps the focus and the typed abstract when the page re-renders or another tab is looked at", async () => {
    const withPdf: Paper = { ...BARE, has_pdf: true };
    stub({ "/projects/demo/papers/p-2": withPdf });
    const onClose = vi.fn();
    const { rerender } = render(<PaperViewer slug="demo" paper={withPdf} inLibrary onClose={onClose} person="dana" />);
    await userEvent.click(await screen.findByRole("tab", { name: "Details" }));
    await userEvent.click(await screen.findByRole("button", { name: "Add the abstract" }));
    await userEvent.type(screen.getByLabelText("Abstract"), "Half");
    // the parent renders again with a new onClose, as it does on every project event
    const again = vi.fn();
    rerender(<PaperViewer slug="demo" paper={withPdf} inLibrary onClose={again} person="dana" />);
    expect(screen.getByLabelText("Abstract")).toHaveFocus();
    await userEvent.keyboard(" an abstract");
    expect(screen.getByLabelText("Abstract")).toHaveValue("Half an abstract");
    // a look at the PDF to copy the rest does not lose it
    await userEvent.click(screen.getByRole("tab", { name: "PDF" }));
    await userEvent.keyboard("{Escape}"); // nor does Escape while the other tab is showing
    expect(again).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("tab", { name: "Details" }));
    expect(screen.getByLabelText("Abstract")).toHaveValue("Half an abstract");
  });

  it("says the role is read-only before saving, and offers nothing to edit outside the library", async () => {
    stub({ "/projects/demo/papers/p-2": BARE });
    const { unmount } = render(<CanWrite.Provider value={false}><PaperViewer slug="demo" paper={BARE} inLibrary onClose={() => {}} person="dana" /></CanWrite.Provider>);
    await userEvent.click(await screen.findByRole("button", { name: "Add the abstract" }));
    await userEvent.type(screen.getByLabelText("Abstract"), "Text");
    expect(screen.getByRole("button", { name: "Save the abstract" })).toBeDisabled();
    expect(screen.getByText(/read-only, so you cannot save/)).toBeInTheDocument();
    unmount();
    render(<PaperViewer slug="demo" paper={BARE} inLibrary={false} onClose={() => {}} person="dana" />);
    expect(screen.getByText("The database gave no abstract.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add the abstract" })).not.toBeInTheDocument();
  });
});
