import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import DirectionCards, { pilotNote } from "./DirectionCards";
import type { Directions } from "../../api";
import { OWN_MODEL_NEEDED, RunHeld } from "../../access";

const FOUND: Directions = {
  version: 1,
  request: "something about chatbots and students",
  notes: null,
  directions: [
    {
      id: "D1",
      title: "Academic performance",
      review_question: "How do chatbots affect grades?",
      finds: "Effects on grades.",
      helps: "Teachers.",
      scope: "medium",
      query: "chatbot AND grades",
      pilot: {
        database: "openalex",
        total: 48929,
        reason: null,
        examples: [{ id: "openalex-W1", title: "A chatbot study", year: 2023, venue: null, doi: null, url: null, abstract: "About grades." }],
      },
    },
    {
      id: "D2",
      title: "Wellbeing",
      review_question: "How do chatbots affect wellbeing?",
      finds: "Effects on wellbeing.",
      helps: "Counsellors.",
      scope: "broad",
      query: "chatbot AND wellbeing",
      pilot: { database: "openalex", total: null, reason: "openalex: HTTP 503", examples: [] },
    },
  ],
};

function stub(found: Directions | { version: null; directions: [] }, job: unknown = { job_id: "job-1", state: "done", result: { ok: true } }) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (url === "/api/projects/demo/checkpoints/scoping/directions") return new Response(JSON.stringify(found), { status: 200 });
      if (url === "/api/projects/demo/jobs/job-1") return new Response(JSON.stringify(job), { status: 200 });
      return new Response(JSON.stringify({ job_id: "job-1" }), { status: 202 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

const props = { slug: "demo", person: "dana", revision: 0, canDraft: true, folded: false, onStarted: vi.fn(), onError: vi.fn(), onFailed: vi.fn() };

describe("DirectionCards", () => {
  it("says so when it is folded with no directions and has a line to say, and nothing without one (H14-1d)", async () => {
    const calls = stub({ version: null, directions: [] });
    const { rerender } = render(<DirectionCards {...props} folded none="No directions were explored." />);
    expect(await screen.findByText("No directions were explored.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Explore directions" })).not.toBeInTheDocument();
    rerender(<DirectionCards {...props} folded />);
    expect(screen.queryByText("No directions were explored.")).not.toBeInTheDocument();
    expect(calls.length).toBeGreaterThan(0);
  });

  it("shows each direction with its pilot count and examples", async () => {
    stub(FOUND);
    render(<DirectionCards {...props} />);
    expect(await screen.findByText("How do chatbots affect grades?")).toBeInTheDocument();
    expect(screen.getByText("~48,929")).toBeInTheDocument();
    expect(screen.getByText("Quick search not run: openalex: HTTP 503")).toBeInTheDocument();
    expect(screen.getByText("You asked: “something about chatbots and students”")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "A chatbot study" }));
    expect(screen.getByRole("dialog", { name: "A chatbot study" })).toBeInTheDocument();
    expect(screen.getByText("About grades.")).toBeInTheDocument();
  });

  it("drafts the chosen direction", async () => {
    const calls = stub(FOUND);
    const onStarted = vi.fn();
    const onDrafting = vi.fn();
    render(<DirectionCards {...props} onStarted={onStarted} onDrafting={onDrafting} />);
    // exploring again starts a run too, but no draft: the page is not told one is coming
    await userEvent.click(await screen.findByRole("button", { name: "Explore again" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalledTimes(1));
    expect(onDrafting).not.toHaveBeenCalled();
    const card = (await screen.findByText("Wellbeing")).closest("li")!;
    await waitFor(() => expect(within(card).getByRole("button", { name: "Draft this" })).toBeEnabled(), { timeout: 3000 });
    await userEvent.click(within(card).getByRole("button", { name: "Draft this" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalledWith('Drafting the protocol for "Wellbeing".'));
    expect(onDrafting).toHaveBeenCalledTimes(1);
    expect(calls.some((c) => c.url === "/api/projects/demo/checkpoints/scoping/directions/D2/draft")).toBe(true);
  });

  it("holds Explore and Draft this, with the reason, without a model connection (#995)", async () => {
    const calls = stub(FOUND);
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <DirectionCards {...props} />
      </RunHeld.Provider>,
    );
    const explore = await screen.findByRole("button", { name: "Explore again" });
    const drafts = screen.getAllByRole("button", { name: "Draft this" });
    for (const button of [explore, ...drafts]) {
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute("title", OWN_MODEL_NEEDED);
    }
    expect(calls.filter((c) => !c.url.endsWith("/scoping/directions"))).toEqual([]); // only the directions were read
  });

  it("cannot draft while a draft awaits review, and folds away under a draft", async () => {
    stub(FOUND);
    const { rerender } = render(<DirectionCards {...props} canDraft={false} />);
    expect((await screen.findAllByRole("button", { name: "Draft this" }))[0]).toBeDisabled();
    rerender(<DirectionCards {...props} canDraft={false} folded />);
    expect(await screen.findByText("Directions explored (v1)")).toBeInTheDocument();
  });

  it("invites exploring when there are no directions yet", async () => {
    const calls = stub({ version: null, directions: [] });
    const onStarted = vi.fn();
    render(<DirectionCards {...props} onStarted={onStarted} />);
    await userEvent.click(await screen.findByRole("button", { name: "Explore directions" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(calls.find((c) => c.url.endsWith("/scoping/explore"))?.body).toEqual({ request: "" });
  });

  it("says why exploring failed: the stage does not move, so only the job tells", async () => {
    stub({ version: null, directions: [] }, { job_id: "job-1", state: "done", result: { ok: false, stop_reason: "invalid_output", reason: "invalid_output: fewer than two directions" } });
    const onFailed = vi.fn();
    render(<DirectionCards {...props} onFailed={onFailed} />);
    await userEvent.click(await screen.findByRole("button", { name: "Explore directions" }));
    await waitFor(() => expect(onFailed).toHaveBeenCalledWith("Exploring directions failed: invalid_output: fewer than two directions", "job-1"), { timeout: 3000 });
  });
});

describe("pilotNote (H2-16b)", () => {
  it("reads searching switched off as one short line, and other reasons as they are", () => {
    expect(
      pilotNote("searching is switched off: papers are added by upload (set LITERATE_SEARCH=on to search the databases)"),
    ).toBe("Quick search off: papers are added by upload");
    expect(pilotNote("arxiv: HTTP 429")).toBe("Quick search not run: arxiv: HTTP 429");
    expect(pilotNote(null)).toBe("Quick search not run: no pilot");
  });
});

