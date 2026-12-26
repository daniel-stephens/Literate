import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import LibraryMetadata from "./LibraryMetadata";
import type { Paper } from "../../api";

const PAPERS: Paper[] = [
  { id: "a", title: "Alpha", year: 2024, venue: "NeurIPS", authors: ["Ada Lovelace"], source: "upload", found_via: "upload" },
  { id: "b", title: "Beta", year: 2022, venue: "NeurIPS", authors: ["Ada Lovelace", "Alan Turing"], source: "arxiv", found_via: "search:r-1" },
  { id: "c", title: "Gamma", source: "upload", found_via: "upload" },
];

let asked: string[] = [];

function mockPapers(answer: Paper[] | number) {
  asked = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      asked.push(url);
      if (typeof answer === "number") return new Response(JSON.stringify({ detail: "The library could not be read." }), { status: answer });
      return new Response(JSON.stringify({ papers: answer }), { status: 200 });
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

async function show(papers: Paper[] | number = PAPERS, onOpen = vi.fn()) {
  mockPapers(papers);
  render(<LibraryMetadata slug="demo" papers={typeof papers === "number" ? 0 : papers.length} onOpen={onOpen} />);
  await userEvent.click(screen.getByRole("button", { name: "Show the counts" }));
  return onOpen;
}

describe("the metadata view of the gathered papers (H13-8)", () => {
  it("is closed at first and asks for nothing until it is opened", async () => {
    mockPapers(PAPERS);
    render(<LibraryMetadata slug="demo" papers={3} onOpen={vi.fn()} />);
    const section = screen.getByRole("region", { name: "What the library holds" });
    expect(within(section).getByRole("button", { name: "Show the counts" })).toHaveAttribute("aria-expanded", "false");
    expect(asked).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Show the counts" }));
    expect(asked).toEqual(["/api/projects/demo/papers"]);
    expect(screen.getByRole("button", { name: "Hide the counts" })).toHaveAttribute("aria-expanded", "true");
  });

  it("shows the five groups, each value named with its count", async () => {
    await show();
    for (const name of ["Year", "Venue", "Authors", "Source", "How found"]) {
      expect(await screen.findByRole("region", { name })).toBeInTheDocument();
    }
    const year = screen.getByRole("region", { name: "Year" });
    expect(within(year).getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual([
      "2022: 1 paper",
      "2024: 1 paper",
      "Unknown: 1 paper",
    ]);
    expect(within(screen.getByRole("region", { name: "Venue" })).getByRole("button", { name: "NeurIPS: 2 papers" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Source" })).getByRole("button", { name: "Uploaded: 2 papers" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "How found" })).getByRole("button", { name: "Database search: 1 paper" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Authors" })).getByText("A paper counts once for each of its authors.")).toBeInTheDocument();
  });

  it("draws each bar as its share of the group's largest count", async () => {
    await show();
    const venue = await screen.findByRole("region", { name: "Venue" });
    const bar = (name: string) =>
      within(venue).getByRole("button", { name }).querySelector(".metadata-bar > span") as HTMLElement;
    expect(bar("NeurIPS: 2 papers")).toHaveStyle({ width: "100%" });
    expect(bar("Not recorded: 1 paper")).toHaveStyle({ width: "50%" });
  });

  it("lists a pressed value's papers, and opens one in the viewer", async () => {
    const onOpen = await show();
    const venue = await screen.findByRole("region", { name: "Venue" });
    const value = within(venue).getByRole("button", { name: "NeurIPS: 2 papers" });
    await userEvent.click(value);
    expect(value).toHaveAttribute("aria-expanded", "true");
    const papers = within(venue).getByRole("list", { name: "Papers: NeurIPS" });
    expect(within(papers).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Alpha · 2024", "Beta · 2022"]);
    await userEvent.click(within(papers).getByRole("button", { name: "Beta" }));
    expect(onOpen).toHaveBeenCalledWith(PAPERS[1], true);
    // pressing it again puts the list away
    await userEvent.click(value);
    expect(within(venue).queryByRole("list", { name: "Papers: NeurIPS" })).not.toBeInTheDocument();
  });

  it("shows the ten most frequent authors, then all on request", async () => {
    const many: Paper[] = Array.from({ length: 12 }, (_, i) => ({ id: `p${i}`, title: `P${i}`, authors: [`Author ${i + 10}`] }));
    await show(many);
    const authors = await screen.findByRole("region", { name: "Authors" });
    expect(within(authors).getAllByRole("button", { name: /: 1 paper$/ })).toHaveLength(10);
    await userEvent.click(within(authors).getByRole("button", { name: "Show all 12" }));
    expect(within(authors).getAllByRole("button", { name: /: 1 paper$/ })).toHaveLength(12);
    expect(within(authors).getByRole("button", { name: "Show the 10 most frequent" })).toBeInTheDocument();
  });

  it("reads the list again when the library's size changes while it is open", async () => {
    mockPapers(PAPERS);
    const { rerender } = render(<LibraryMetadata slug="demo" papers={3} onOpen={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "Show the counts" }));
    const found = await screen.findByRole("region", { name: "How found" });
    expect(within(found).getByRole("button", { name: "Uploaded: 2 papers" })).toBeInTheDocument();
    // a paper is uploaded: the count the page gives changes, and the view asks again
    mockPapers([...PAPERS, { id: "d", title: "Delta", source: "upload", found_via: "upload" }]);
    rerender(<LibraryMetadata slug="demo" papers={4} onOpen={vi.fn()} />);
    expect(await within(found).findByRole("button", { name: "Uploaded: 3 papers" })).toBeInTheDocument();
    expect(asked).toEqual(["/api/projects/demo/papers"]); // one more read, of the new list
  });

  it("shows a long name in full on hover, and names its body only while it is open", async () => {
    const long = "Proceedings of the Fortieth International Conference on Machine Learning";
    mockPapers([{ id: "a", title: "Alpha", venue: long }]);
    render(<LibraryMetadata slug="demo" papers={1} onOpen={vi.fn()} />);
    const toggle = screen.getByRole("button", { name: "Show the counts" });
    expect(toggle).not.toHaveAttribute("aria-controls"); // nothing to point at while closed
    await userEvent.click(toggle);
    const body = document.getElementById(screen.getByRole("button", { name: "Hide the counts" }).getAttribute("aria-controls")!);
    expect(body).not.toBeNull();
    expect(await screen.findByTitle(long)).toHaveTextContent(long);
  });

  it("says an empty library has nothing to count", async () => {
    await show([]);
    expect(await screen.findByText("No papers yet: there is nothing to count.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Year" })).not.toBeInTheDocument();
  });

  it("says so when the library cannot be read", async () => {
    await show(500);
    expect(await screen.findByRole("alert")).toHaveTextContent("The library could not be read.");
  });
});
