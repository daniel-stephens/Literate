import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import AmendProtocol, { amendedMessage } from "./AmendProtocol";
import type { Amendment } from "./api";

const TEXT = "review_question: How?\nquestions:\n- {id: Q1, text: Which benchmark?}\n";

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
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={onDone} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    const save = screen.getByRole("button", { name: "Save amendment" });
    expect(save).toBeDisabled(); // nothing changed and no reason yet
    const editor = screen.getByLabelText("Amended protocol YAML");
    await userEvent.type(editor, "inclusion:\n- {{id: I1, text: Evaluates a large model}\n");
    expect(save).toBeDisabled(); // still no reason
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "  Large models only. ");
    await userEvent.click(save);
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(amendedMessage(AMENDMENT)));
    expect(posts).toEqual([
      { by: "dana", text: `${TEXT}inclusion:\n- {id: I1, text: Evaluates a large model}\n`, reason: "Large models only." },
    ]);
    expect(screen.queryByLabelText("Amended protocol YAML")).toBeNull(); // closed after saving
  });

  it("shows the server's refusal and keeps the edit", async () => {
    stub([], { status: 422, body: { detail: "the amendment changes nothing in protocol v1" } });
    const onDone = vi.fn();
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={onDone} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    await userEvent.type(screen.getByLabelText("Amended protocol YAML"), "# a comment\n");
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Why");
    await userEvent.click(screen.getByRole("button", { name: "Save amendment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("changes nothing");
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Amended protocol YAML")).toHaveValue(`${TEXT}# a comment\n`);
  });

  it("will not save an edit started before another amendment", async () => {
    const posts = stub([]);
    const view = render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Amend the protocol" }));
    await userEvent.type(screen.getByLabelText("Amended protocol YAML"), "# mine\n");
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Why");
    const amended = `${TEXT}exclusion:\n- {id: E1, text: Not in English}\n`;
    view.rerender(<AmendProtocol slug="demo" person="dana" text={amended} revision={1} onDone={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("amended while you were editing");
    expect(screen.getByRole("button", { name: "Save amendment" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.getByLabelText("Amended protocol YAML")).toHaveValue(amended);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts).toEqual([]);
  });

  it("says when the amendments cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "disk error" }), { status: 500 })));
    render(<AmendProtocol slug="demo" person="dana" text={TEXT} revision={0} onDone={() => {}} />);
    expect(await screen.findByText(/Could not load the amendments: disk error/)).toBeInTheDocument();
  });

  it("needs the person's name", () => {
    stub([]);
    render(<AmendProtocol slug="demo" person=" " text={TEXT} revision={0} onDone={() => {}} />);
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
});
