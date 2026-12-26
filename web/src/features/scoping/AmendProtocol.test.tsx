import { CanWrite } from "../../access";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import AmendProtocol, { amendedMessage } from "./AmendProtocol";
import type { Amendment } from "../../api";

const TEXT = "review_question: How?\nquestions:\n- {id: Q1, text: Which benchmark?}\n";

/** The same protocol as the view's structured `protocol` fact. */
const PROTOCOL = {
  review_question: "How?",
  research_questions: [],
  questions: [
    {
      id: "Q1",
      text: "Which benchmark?",
      answer_type: "text",
      categories: [],
      kind: "extract",
      serves: [],
      source: "agent",
      duplicate_of: null,
    },
  ],
  inclusion: [],
  exclusion: [],
  recommendation: null,
  clarifying_questions: [],
  suggestions: [],
};

const AMENDMENT: Amendment = {
  from_version: 1,
  version: 2,
  by: "dana",
  reason: "Large models only.",
  changes: {
    review_question: false,
    research_questions: [{ id: "RQ2", change: "added" }],
    criteria: [{ id: "I1", change: "changed" }],
    questions: [],
    other: false,
  },
  went_back_to: "filter",
};

/** A server with the given amendments; POST answers ``answer`` (or an error); returns the bodies. */
function stub(history: Amendment[], answer: { status: number; body: unknown } = { status: 200, body: AMENDMENT }) {
  const posts: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      if (url === "/api/projects/demo/protocol/amendments" && (init?.method ?? "GET") === "GET")
        return json({ amendments: history });
      if (url === "/api/projects/demo/protocol/amendments" && init?.method === "POST") {
        posts.push(JSON.parse(String(init.body)));
        return json(answer.body, answer.status);
      }
      return json({ detail: `unexpected ${url}` }, 500);
    }),
  );
  return posts;
}

afterEach(() => vi.unstubAllGlobals());

describe("AmendProtocol", () => {
  it("saves the edited protocol with the reason and says where the review is", async () => {
    const posts = stub([]);
    const onDone = vi.fn();
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} protocol={PROTOCOL} revision={0} onDone={onDone} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    const save = screen.getByRole("button", { name: "Save amendment" });
    expect(save).toBeDisabled(); // nothing changed and no reason yet
    await userEvent.click(screen.getByRole("button", { name: "Add an inclusion criterion" }));
    await userEvent.type(screen.getByLabelText("I1 text"), "Evaluates a large model");
    expect(save).toBeDisabled(); // still no reason
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "  Large models only. ");
    await userEvent.click(save);
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(amendedMessage(AMENDMENT)));
    expect(posts).toHaveLength(1);
    const sent = posts[0] as { by: string; text: string; reason: string };
    expect([sent.by, sent.reason]).toEqual(["dana", "Large models only."]);
    expect(JSON.parse(sent.text)).toEqual({ ...PROTOCOL, inclusion: [{ id: "I1", text: "Evaluates a large model" }] });
    expect(screen.queryByRole("button", { name: "Save amendment" })).toBeNull(); // closed after saving
  });

  it("opens as text when the protocol could not be read, and keeps the edit on a refusal", async () => {
    stub([], { status: 422, body: { detail: "the amendment changes nothing in protocol v1" } });
    const onDone = vi.fn();
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={onDone} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    await userEvent.type(screen.getByLabelText("Protocol text"), "# a comment\n");
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Why");
    await userEvent.click(screen.getByRole("button", { name: "Save amendment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("changes nothing");
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Protocol text")).toHaveValue(`${TEXT}# a comment\n`);
  });

  it("will not save an edit started before another amendment", async () => {
    const posts = stub([]);
    const view = render(
      <AmendProtocol slug="demo" person="dana" text={TEXT} protocol={PROTOCOL} revision={0} onDone={() => {}} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    await userEvent.type(screen.getByLabelText("Q1 text"), " Mine");
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Why");
    const amended = { ...PROTOCOL, exclusion: [{ id: "E1", text: "Not in English" }] };
    view.rerender(
      <AmendProtocol slug="demo" person="dana" text={`${TEXT}# v2\n`} protocol={amended} revision={1} onDone={() => {}} />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("amended while you were editing");
    expect(screen.getByRole("button", { name: "Save amendment" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.getByLabelText("Q1 text")).toHaveValue("Which benchmark?"); // the current version
    expect(screen.getByLabelText("E1 text")).toHaveValue("Not in English");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts).toEqual([]);
  });

  it("says when the amendments cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "disk error" }), { status: 500 })));
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={() => {}} />);
    expect(await screen.findByText(/Could not load the amendments: disk error/)).toBeInTheDocument();
  });

  it("offers a read-only member no amendment", () => {
    stub([]);
    render(<CanWrite.Provider value={false}><AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={() => {}} /></CanWrite.Provider>);
    expect(screen.getByRole("button", { name: "Amend the protocol" })).toBeDisabled();
  });

  it("lists the amendments with their reasons and changes", async () => {
    stub([AMENDMENT]);
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={() => {}} />);
    const item = await screen.findByText(/Large models only\./);
    expect(item.closest("li")).toHaveTextContent("v1 → v2 by dana: Large models only. (RQ2 added, I1 changed)");
  });

  it("words where the review is after saving", () => {
    expect(amendedMessage(AMENDMENT)).toContain("back there for your check");
    expect(amendedMessage({ ...AMENDMENT, went_back_to: null })).toBe(
      "Protocol amended: now v2. Work on unchanged criteria and questions is kept.",
    );
  });

  it("sends the version the edit started from, and says when the current one could not be checked (#324)", async () => {
    const posts = stub([], { status: 409, body: { detail: "this amendment was written against protocol v2, but v3 is in force now" } });
    const view = render(<AmendProtocol slug="demo" person="dana" text={TEXT} version={2} revision={0} onDone={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    expect(screen.queryByText(/Could not check the current version/)).toBeNull();
    // the page's re-read of the protocol failed while the edit is open: said, saving still allowed
    view.rerender(<AmendProtocol slug="demo" person="dana" text={TEXT} version={2} checkFailed revision={0} onDone={() => {}} />);
    expect(screen.getByText(/Could not check the current version/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Protocol text"), "# a comment\n");
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Why");
    await userEvent.click(screen.getByRole("button", { name: "Save amendment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("v3 is in force now"); // the server refused it
    expect((posts[0] as { base_version?: number }).base_version).toBe(2);
  });

  it("is stale when the version moved on, though the text came back the same (#324)", async () => {
    stub([]);
    const view = render(<AmendProtocol slug="demo" person="dana" text={TEXT} version={2} revision={0} onDone={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    view.rerender(<AmendProtocol slug="demo" person="dana" text={TEXT} version={4} revision={0} onDone={() => {}} />);
    expect(screen.getByText(/The protocol was amended while you were editing/)).toBeInTheDocument();
  });
});

describe("overlapping reads of the amendments (#903)", () => {
  /** Hold the history reads; the n-th answers with the n-th of `answers` (reasons, or a status code). */
  function hold(answers: (string[] | number)[]) {
    const held: (() => void)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            const given = answers[held.length];
            held.push(() =>
              resolve(
                typeof given === "number"
                  ? new Response(JSON.stringify({ detail: "the server is busy" }), { status: given })
                  : new Response(JSON.stringify({ amendments: given.map((reason, i) => ({ ...AMENDMENT, version: i + 1, reason })) })),
              ),
            );
          }),
      ),
    );
    return held;
  }
  const props = { slug: "demo", person: "dana", text: TEXT, onDone: () => {} };

  it("shows a history that comes while a later read runs, and not one that comes after a later answer", async () => {
    const held = hold([["first"], ["first", "second"], ["first", "second", "fourth"], ["first", "second", "third"]]);
    const { rerender } = render(<AmendProtocol {...props} revision={0} />);
    rerender(<AmendProtocol {...props} revision={1} />); // a run's event: a second read starts
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0]()); // the first answers while the second still runs
    expect(await screen.findByText(/: first/)).toBeInTheDocument();
    await act(async () => held[1]());
    expect(await screen.findByText(/: second/)).toBeInTheDocument();
    rerender(<AmendProtocol {...props} revision={2} />);
    rerender(<AmendProtocol {...props} revision={3} />);
    await waitFor(() => expect(held).toHaveLength(4));
    await act(async () => held[3]()); // the later read answers first
    expect(await screen.findByText(/: third/)).toBeInTheDocument();
    await act(async () => held[2]()); // the earlier one comes after it: not shown
    expect(screen.queryByText(/: fourth/)).not.toBeInTheDocument();
  });

  it("says nothing of a read that failed while a later one still runs", async () => {
    const held = hold([503, ["first"]]);
    const { rerender } = render(<AmendProtocol {...props} revision={0} />);
    rerender(<AmendProtocol {...props} revision={1} />);
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0]()); // fails while the second still runs
    await act(async () => {});
    expect(screen.queryByText(/Could not load the amendments/)).not.toBeInTheDocument();
    await act(async () => held[1]());
    expect(await screen.findByText(/: first/)).toBeInTheDocument();
    expect(screen.queryByText(/Could not load the amendments/)).not.toBeInTheDocument();
  });
});
