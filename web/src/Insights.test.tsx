import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import Insights from "./Insights";
import type { InsightBucket, Insights as Data } from "./api";

function bucket(key: string, label: string, ids: string[], count = ids.length): InsightBucket {
  return { key, label, count, paper_ids: ids };
}

function data(overrides: Partial<Data> = {}): Data {
  return {
    protocol_version: 1,
    identification: {
      records_from_databases: 3,
      records_from_uploads: 1,
      records_from_citation_searching: 0,
      duplicates_removed: 2,
      missing_plans: [],
    },
    flow: {
      library: bucket("library", "Papers in the library", ["a", "b", "c", "d"]),
      agent_screened: bucket("agent_screened", "Screened by the agent", ["a", "b", "c"]),
      agent_removed: bucket("agent_removed", "Removed by the agent", ["b"]),
      after_agent: bucket("after_agent", "Left after the agent", ["a", "c", "d"]),
      person_removed: bucket("person_removed", "Taken off by a person", ["c"]),
      person_restored: bucket("person_restored", "Put back by a person", []),
      after_person: bucket("after_person", "Left after a person", ["a", "d"]),
      included: bucket("included", "Included", ["a"]),
      unsure: bucket("unsure", "Unsure", []),
      undecided: bucket("undecided", "Not decided yet", ["d"]),
    },
    exclusion_reasons: [bucket("E1", "Not in English", ["b", "c"])],
    deciders: [
      bucket("agent", "The agent alone", ["b"]),
      bucket("agreed", "The agent, and a person agreed", ["a"]),
      bucket("changed", "The agent, and a person changed it", ["c"]),
      bucket("person", "A person alone", []),
    ],
    years: [
      {
        year: "2025",
        library: bucket("library", "In the library", ["a", "b"]),
        included: bucket("included", "Included", ["a"]),
      },
    ],
    sources: [bucket("upload", "Uploaded", ["a", "b", "c", "d"])],
    answers: [],
    quote_checks: [bucket("exact", "Exact match on the cited page", [])],
    ...overrides,
  };
}

const PAPERS = ["a", "b", "c", "d"].map((id) => ({ id, title: `Paper ${id}`, year: 2025 }));

function stub(body: Data, status = 200) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const json = (value: unknown, code = 200) => new Response(JSON.stringify(value), { status: code });
      if (url === "/api/projects/demo/insights") {
        return status === 200 ? json(body) : json({ detail: "the log is unreadable" }, status);
      }
      if (url === "/api/projects/demo/papers") return json({ papers: PAPERS });
      if (url.startsWith("/api/projects/demo/papers/")) return json(PAPERS[0]);
      return json({}, 404);
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("Insights", () => {
  it("shows every step of the flow with its count", async () => {
    stub(data());
    render(<Insights slug="demo" revision={0} />);
    const flow = await screen.findByRole("region", { name: "Flow of papers" });
    for (const [label, count] of [
      ["Papers in the library", "4"],
      ["Screened by the agent", "3"],
      ["Removed by the agent", "1"],
      ["Left after the agent", "3"],
      ["Taken off by a person", "1"],
      ["Put back by a person", "0"],
      ["Left after a person", "2"],
      ["Included", "1"],
      ["Excluded in total", "2"],
      ["Unsure", "0"],
      ["Not decided yet", "1"],
    ]) {
      expect(within(flow).getByRole("button", { name: `${label}: ${count}` })).toBeInTheDocument();
    }
    expect(within(flow).getByText("Duplicates removed")).toBeInTheDocument();
    expect(screen.getByText("A person checked 2 of the agent's decisions and changed 1.")).toBeInTheDocument();
  });

  it("opens the papers behind a number, and a paper in the viewer", async () => {
    stub(data());
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    await user.click(await screen.findByRole("button", { name: "Removed by the agent: 1" }));
    const list = screen.getByRole("region", { name: "Papers: Removed by the agent" });
    await user.click(within(list).getByRole("button", { name: "Paper b" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("opens the papers behind a bar, and closes them on a second click", async () => {
    stub(data());
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    const bar = await screen.findByRole("button", { name: "E1: Not in English: 2" });
    await user.click(bar);
    const list = screen.getByRole("region", { name: "Papers: E1: Not in English" });
    expect(within(list).getByText("Paper c")).toBeInTheDocument();
    await user.click(bar);
    expect(screen.queryByRole("region", { name: "Papers: E1: Not in English" })).toBeNull();
  });

  it("says an inclusion criterion was not met and an exclusion criterion was, wherever it is named", async () => {
    stub(
      data({
        exclusion_reasons: [
          bucket("I1", "Evaluates an LLM", ["b"]),
          bucket("E1", "Not in English", ["c"]),
          bucket("manual", "Another reason, written by a person", ["a"]),
        ],
      }),
    );
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    const bar = await screen.findByRole("button", { name: "Did not meet I1: Evaluates an LLM: 1" });
    expect(screen.getByRole("button", { name: "E1: Not in English: 1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Another reason, written by a person: 1" })).toBeInTheDocument();
    await user.click(bar);
    expect(screen.getByRole("region", { name: "Papers: Did not meet I1: Evaluates an LLM" })).toBeInTheDocument();
  });

  it("charts the years, and each year's library and included papers open apart", async () => {
    const year = (name: string, library: string[], included: string[]) => ({
      year: name,
      library: bucket("library", "In the library", library),
      included: bucket("included", "Included", included),
    });
    stub(data({ years: [year("2024", ["c"], []), year("2025", ["a", "b"], ["a"]), year("unknown", ["d"], [])] }));
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    const card = await screen.findByRole("region", { name: "Publication year" });
    expect(within(card).getByRole("button", { name: "2024: 0 included" })).toBeDisabled();
    expect(within(card).getByRole("button", { name: "Year unknown: 1 in the library" })).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "2025: 2 in the library" }));
    const library = within(card).getByRole("region", { name: "Papers: 2025, in the library" });
    expect(within(library).getByText("Paper b")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "2025: 1 included" }));
    const included = within(card).getByRole("region", { name: "Papers: 2025, included" });
    expect(within(included).getByText("Paper a")).toBeInTheDocument();
    expect(within(included).queryByText("Paper b")).toBeNull();
    await user.click(within(card).getByRole("button", { name: "Year unknown: 1 in the library" }));
    expect(within(card).getByRole("region", { name: "Papers: Year unknown, in the library" })).toBeInTheDocument();
  });

  it("charts the sources and opens their papers", async () => {
    stub(data({ sources: [bucket("search:pubmed", "Search: pubmed", ["a", "b"]), bucket("upload", "Uploaded", ["c"])] }));
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    const card = await screen.findByRole("region", { name: "Where papers came from" });
    await user.click(within(card).getByRole("button", { name: "Search: pubmed: 2" }));
    expect(within(card).getByRole("region", { name: "Papers: Search: pubmed" })).toHaveTextContent("Paper b");
    expect(within(card).getByRole("button", { name: "Uploaded: 1" })).toBeEnabled();
  });

  it("opens every paper excluded in the end, and those the agent screened", async () => {
    stub(data());
    const user = userEvent.setup();
    render(<Insights slug="demo" revision={0} />);
    await user.click(await screen.findByRole("button", { name: "Excluded in total: 2" }));
    const excluded = screen.getByRole("region", { name: "Papers: Excluded in total" });
    expect(within(excluded).getByText("Paper b")).toBeInTheDocument();
    expect(within(excluded).getByText("Paper c")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Screened by the agent: 3" }));
    expect(screen.getByRole("region", { name: "Papers: Screened by the agent" })).toBeInTheDocument();
  });

  it("says when a chart has nothing yet, though the library has papers", async () => {
    const base = data();
    stub(data({ exclusion_reasons: [], deciders: base.deciders.map((b) => bucket(b.key, b.label, [])) }));
    render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByText("No paper has been excluded yet.")).toBeInTheDocument();
    expect(screen.getByText("No paper has been decided yet.")).toBeInTheDocument();
  });

  it("keeps an open list to the latest counts, and closes it when its number is gone", async () => {
    const base = data();
    stub(base);
    const user = userEvent.setup();
    const { rerender } = render(<Insights slug="demo" revision={0} />);
    await user.click(await screen.findByRole("button", { name: "E1: Not in English: 2" }));
    stub(data({ exclusion_reasons: [bucket("E1", "Not in English", ["b", "c", "d"])] }));
    rerender(<Insights slug="demo" revision={1} />);
    await screen.findByRole("button", { name: "E1: Not in English: 3" });
    const list = screen.getByRole("region", { name: "Papers: E1: Not in English" });
    expect(within(list).getByText("Paper d")).toBeInTheDocument();
    stub(data({ exclusion_reasons: [] }));
    rerender(<Insights slug="demo" revision={2} />);
    await screen.findByText("No paper has been excluded yet.");
    expect(screen.queryByRole("region", { name: "Papers: E1: Not in English" })).toBeNull();
  });

  it("closes an open list when its number falls to zero", async () => {
    const base = data();
    stub(base);
    const user = userEvent.setup();
    const { rerender } = render(<Insights slug="demo" revision={0} />);
    await user.click(await screen.findByRole("button", { name: "The agent alone: 1" }));
    stub(data({ deciders: base.deciders.map((b) => (b.key === "agent" ? bucket(b.key, b.label, []) : b)) }));
    rerender(<Insights slug="demo" revision={1} />);
    await screen.findByRole("button", { name: "The agent alone: 0" });
    expect(screen.queryByRole("region", { name: "Papers: The agent alone" })).toBeNull();
  });

  it("makes each box's parts add up: what is left splits below, and the excluded sit beside it", async () => {
    stub(data());
    render(<Insights slug="demo" revision={0} />);
    const left = await screen.findByRole("button", { name: "Left after a person: 2" });
    const row = left.closest(".flow-row") as HTMLElement;
    expect(within(row).getByRole("button", { name: "Excluded in total: 2" })).toBeInTheDocument();
    const result = document.querySelector(".flow-result") as HTMLElement;
    expect(within(result).getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual([
      "Included: 1",
      "Unsure: 0",
      "Not decided yet: 1",
    ]);
  });

  it("does not call an unchecked quote checked", async () => {
    stub(
      data({
        quote_checks: [
          bucket("exact", "Exact match on the cited page", ["a"], 2),
          bucket("unchecked", "Not checked", ["b"], 1),
        ],
      }),
    );
    render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByText(/2 of 3 quoted answers checked/)).toBeInTheDocument();
  });

  it("does not let a zero be opened", async () => {
    stub(data());
    render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByRole("button", { name: "Put back by a person: 0" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "A person alone: 0" })).toBeDisabled();
  });

  it("says when a search plan is missing", async () => {
    const base = data();
    stub(data({ identification: { ...base.identification, missing_plans: [1] } }));
    render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByRole("note")).toHaveTextContent("search plan file is missing (version 1)");
  });

  it("leaves out quote checks and answers until there are some", async () => {
    stub(data());
    render(<Insights slug="demo" revision={0} />);
    await screen.findByRole("region", { name: "Flow of papers" });
    expect(screen.queryByRole("region", { name: "Do the quotes hold up?" })).toBeNull();
    expect(screen.getByText(/appear here once included papers are reviewed/)).toBeInTheDocument();
  });

  it("charts answers and quote checks once they exist, with zero categories shown", async () => {
    stub(
      data({
        answers: [
          {
            question_id: "Q2",
            text: "Which kind?",
            answer_type: "category",
            buckets: [bucket("fiction", "fiction", ["a"]), bucket("email", "email", [])],
          },
        ],
        quote_checks: [bucket("exact", "Exact match on the cited page", ["a"], 3)],
      }),
    );
    render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByRole("region", { name: "Q2. Which kind?" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "email: 0" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Exact match on the cited page: 3" })).toBeEnabled();
  });

  it("says when nothing is in the library, and shows a failed load", async () => {
    const base = data();
    stub(data({ flow: { ...base.flow, library: bucket("library", "Papers in the library", []) } }));
    const { unmount } = render(<Insights slug="demo" revision={0} />);
    expect(await screen.findByText(/no papers are in the library/)).toBeInTheDocument();
    unmount();
    stub(base, 500);
    render(<Insights slug="demo" revision={0} />);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("the log is unreadable"));
  });
});
