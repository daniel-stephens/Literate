import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProtocolPage, { changeSummary, listed, recordLines, standing, versionState } from "./ProtocolPage";
import type { ProtocolVersionHistory } from "../../api";

const NONE = { agent: 0, people: 0 };

function version(overrides: Partial<ProtocolVersionHistory> = {}): ProtocolVersionHistory {
  return {
    version: 1,
    time: "2026-12-01T10:00:00Z",
    in_force: false,
    adopted: false,
    drafted: null,
    edited: null,
    written: false,
    adopted_by: null,
    amendment: null,
    amended: null,
    records: { searches: 0, screening: NONE, fulltext: NONE, answers: NONE, appraisals: NONE },
    counts_now: null,
    ...overrides,
  };
}

const DRAFT = version({ drafted: { by: "scoping-agent", time: "2026-12-01T10:00:00Z" } });
const ADOPTED = version({
  version: 2,
  adopted: true,
  edited: { by: "dana", time: "2026-12-01T11:00:00Z" },
  adopted_by: { by: "dana", time: "2026-12-01T12:00:00Z" },
  records: {
    searches: 1,
    screening: { agent: 30, people: 12 },
    fulltext: NONE,
    answers: { agent: 9, people: 0 },
    appraisals: NONE,
  },
  counts_now: { screening: true, answers: "some", questions: ["Q1", "Q3"] },
});
const AMENDED = version({
  version: 3,
  adopted: true,
  in_force: true,
  amended: { by: "lee", time: "2026-12-05T09:00:00Z" },
  amendment: {
    from_version: 2,
    version: 3,
    by: "lee",
    reason: "Data counts too.",
    changes: { review_question: false, research_questions: [], criteria: [], questions: [{ id: "Q2", change: "changed" }], other: false },
    went_back_to: "review",
  },
  counts_now: { screening: true, answers: "all", questions: ["Q1", "Q2", "Q3"] },
});
const TEXT = "review_question: Why\nquestions:\n- id: Q1\n  text: How\n";

let asked: string[] = [];

function mockApi(versions: ProtocolVersionHistory[] | number, text: string | number = TEXT) {
  asked = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      asked.push(url);
      const one = /\/protocol\/versions\/(\d+)$/.exec(url);
      const answer = one ? text : versions;
      if (typeof answer === "number") return new Response(JSON.stringify({ detail: "It could not be read." }), { status: answer });
      const body = one ? { version: Number(one[1]), text: answer } : { in_force: 3, versions: answer };
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
}

beforeEach(() => window.history.replaceState(null, "", "/reviews/demo/protocol"));
afterEach(() => vi.unstubAllGlobals());

const card = (n: number) => screen.findByRole("region", { name: `Version ${n}` });

describe("the protocol page (H13-7b)", () => {
  it("lists the version in force first, then the others newest first", async () => {
    mockApi([DRAFT, ADOPTED, AMENDED]);
    render(<ProtocolPage slug="demo" />);
    const list = await screen.findByRole("list", { name: "Protocol versions, the one in force first" });
    expect(within(list).getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "Version 3",
      "Version 2",
      "Version 1",
    ]);
    expect(within(await card(3)).getByText("In force")).toBeInTheDocument();
    expect(within(await card(2)).getByText("Adopted earlier")).toBeInTheDocument();
    expect(within(await card(1)).getByText("Draft, never adopted")).toBeInTheDocument();
    expect(asked).toEqual(["/api/projects/demo/protocol/versions"]);
  });

  it("keeps the version in force first when a newer draft exists", () => {
    // review of #731, R1-3: after a go-back to scoping, a redraft is newer than the adopted version
    const redraft = version({ version: 4, drafted: { by: "scoping-agent", time: "2026-12-06T09:00:00Z" } });
    expect(listed([DRAFT, ADOPTED, AMENDED, redraft]).map((v) => v.version)).toEqual([3, 4, 2, 1]);
    expect(listed([DRAFT]).map((v) => v.version)).toEqual([1]); // nothing in force yet
  });

  it("says who did what to each version, and when", async () => {
    mockApi([DRAFT, ADOPTED, AMENDED]);
    render(<ProtocolPage slug="demo" />);
    const drafted = within(await card(1)).getByRole("list", { name: "How version 1 came about" });
    expect(drafted).toHaveTextContent("Drafted by the scoping agent");
    expect(drafted.querySelector("time")).toHaveAttribute("datetime", "2026-12-01T10:00:00Z");
    const adopted = within(await card(2)).getByRole("list", { name: "How version 2 came about" });
    expect(within(adopted).getAllByRole("listitem").map((li) => li.textContent?.split(" · ")[0])).toEqual([
      "Edited by dana",
      "Adopted by dana",
    ]);
  });

  it("shows an amendment's reason, what it changed and where the review went back to", async () => {
    mockApi([ADOPTED, AMENDED]);
    render(<ProtocolPage slug="demo" />);
    const amended = await card(3);
    expect(amended).toHaveTextContent("Amended from version 2 by lee");
    expect(amended).toHaveTextContent("Reason: Data counts too.");
    expect(amended).toHaveTextContent("Changed: Q2 changed");
    expect(amended).toHaveTextContent("The change touched Review, so the review went back there.");
  });

  it("shows what each stage recorded under a version, and whether it still counts", async () => {
    mockApi([DRAFT, ADOPTED, AMENDED]);
    render(<ProtocolPage slug="demo" />);
    const adopted = await card(2);
    expect(within(adopted).getAllByRole("listitem").map((li) => li.textContent)).toEqual(
      expect.arrayContaining([
        "Gather: 1 search",
        "Title and abstract decisions: 30 by the agent, 12 by people",
        "Review answers: 9 by the agent",
      ]),
    );
    expect(adopted).not.toHaveTextContent("Full-text decisions"); // nothing was recorded there
    expect(adopted).toHaveTextContent("Its screening decisions still count under the version in force.");
    expect(adopted).toHaveTextContent(
      "Its answers to Q1, Q3 still count under the version in force; its answers to the other questions no longer do.",
    );
    expect(await card(1)).toHaveTextContent("Nothing was recorded under this version.");
    // the version in force says nothing about still counting: it is the measure
    expect(await card(3)).not.toHaveTextContent("still count");
  });

  it("puts the standing of an earlier version's records in sentences", () => {
    expect(standing(AMENDED)).toEqual([]);
    expect(standing(DRAFT)).toEqual([]);
    // no cause is given: the server also answers "no" for a version whose text it cannot read
    expect(standing({ ...ADOPTED, counts_now: { screening: false, answers: "none", questions: [] } })).toEqual([
      "Its screening decisions no longer count under the version in force.",
      "Its answers no longer count under the version in force.",
    ]);
    expect(standing({ ...ADOPTED, counts_now: { screening: true, answers: "all", questions: ["Q1"] } })[1]).toBe(
      "Its answers still count under the version in force.",
    );
    // only about records the version has (review of #731, R1-4)
    const counts = { screening: true, answers: "all" as const, questions: ["Q1"] };
    const nothing = { searches: 0, screening: NONE, fulltext: NONE, answers: NONE, appraisals: NONE };
    expect(standing({ ...ADOPTED, records: nothing, counts_now: counts })).toEqual([]);
    expect(standing({ ...ADOPTED, records: { ...nothing, fulltext: { agent: 0, people: 2 } }, counts_now: counts })).toEqual([
      "Its screening decisions still count under the version in force.",
    ]);
    expect(standing({ ...ADOPTED, records: { ...nothing, answers: { agent: 3, people: 0 } }, counts_now: counts })).toEqual([
      "Its answers still count under the version in force.",
    ]);
    expect([versionState(AMENDED), versionState(ADOPTED), versionState(DRAFT)]).toEqual([
      "In force",
      "Adopted earlier",
      "Draft, never adopted",
    ]);
    expect(recordLines({ ...ADOPTED.records, searches: 2, fulltext: { agent: 0, people: 4 }, appraisals: { agent: 3, people: 1 } })).toEqual([
      "Gather: 2 searches",
      "Title and abstract decisions: 30 by the agent, 12 by people",
      "Full-text decisions: 4 by people",
      "Review answers: 9 by the agent",
      "Appraisal judgements: 3 by the agent, 1 by people",
    ]);
    const changes = { review_question: true, criteria: [{ id: "I2", change: "added" as const }], questions: [], other: true };
    expect(changeSummary({ ...AMENDED.amendment!, changes })).toBe("the review question; I2 added; other details");
  });

  it("reads a version on request, as a document", async () => {
    mockApi([ADOPTED, AMENDED]);
    render(<ProtocolPage slug="demo" />);
    const adopted = await card(2);
    await userEvent.click(within(adopted).getByRole("button", { name: "Read this version" }));
    expect(asked).toContain("/api/projects/demo/protocol/versions/2");
    expect(await within(adopted).findByRole("article")).toHaveTextContent("Why");
    await userEvent.click(within(adopted).getByRole("button", { name: "Hide this version" }));
    expect(within(adopted).queryByRole("article")).not.toBeInTheDocument();
  });

  it("shows a version's text when it cannot be read as a protocol, and an error when it cannot be loaded", async () => {
    mockApi([ADOPTED], "not: [a protocol");
    const { unmount } = render(<ProtocolPage slug="demo" />);
    await userEvent.click(within(await card(2)).getByRole("button", { name: "Read this version" }));
    expect(await within(await card(2)).findByRole("article")).toHaveTextContent("not: [a protocol");
    unmount();
    mockApi([ADOPTED], 404);
    render(<ProtocolPage slug="demo" />);
    await userEvent.click(within(await card(2)).getByRole("button", { name: "Read this version" }));
    expect(await within(await card(2)).findByRole("alert")).toHaveTextContent("It could not be read.");
  });

  it("says a review has no protocol yet, with a link to Scoping", async () => {
    mockApi([]);
    render(<ProtocolPage slug="demo" />);
    expect(await screen.findByText(/This review has no protocol yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Scoping page" })).toHaveAttribute("href", "/reviews/demo/scoping");
  });

  it("shows an error and a way back when the versions cannot be read", async () => {
    mockApi(500);
    render(<ProtocolPage slug="demo" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("It could not be read.");
    expect(screen.getByRole("link", { name: "Back to the review" })).toHaveAttribute("href", "/reviews/demo");
  });
});
