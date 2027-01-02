// The scoping interview in the chat (H9-1d5): the chat opens itself, the person agrees with a
// restatement by a button, and messages show what they rest on.
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CanWrite, OWN_MODEL_NEEDED, RunHeld } from "../../access";
import ChatPanel from "./ChatPanel";
import type { ChatMessage } from "../../api";
import { FakeEventSource } from "../../setupTests";

function message(role: ChatMessage["role"], text: string, more: Partial<ChatMessage> = {}): ChatMessage {
  return { role, text, stage: "scoping", time: "2026-12-25T00:00:00Z", ...more };
}

const OPENING = ["Let's pin down what this review should do.", "First: what will this review feed into?"];

interface Server {
  history: ChatMessage[];
  checkpoint: string;
  status: string;
  pending: boolean;
  /** What `POST …/confirm` answers: the held question, or a status for a refusal. */
  confirm: string | number;
  calls: { method: string; path: string; body: unknown }[];
  /** When set, a talk waits for this before it answers (a reply under way). */
  hold?: Promise<void>;
  /** `POST …/open`: a status for a failure, or "elsewhere" when another tab opened it just before. */
  open?: number | "elsewhere";
}

let server: Server;

function stub() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api\/projects\/demo/, "");
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      server.calls.push({ method, path, body });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "") {
        return json({ checkpoint: server.checkpoint, status: server.status, slug: "demo", name: "Demo", review_type: "scoping", settings_bundle: "scoping", protocol_version: 0, done: false, papers: 0, decisions: 0, answers: 0, spent_usd: 0, send_back_notes: [] });
      }
      if (method === "GET" && path === "/chat") return json({ messages: server.history });
      if (method === "GET" && path === "/checkpoints/scoping/understanding") {
        return json({ understanding: [], ready: false, pending: server.pending, questions_asked: 1, question_limit: 10 });
      }
      if (method === "GET" && path === "/attachments") return json({ attachments: [] });
      if (method === "GET" && path === "/config") return json({ runtime: null, model: null, databases: null });
      if (method === "POST" && path === "/checkpoints/scoping/run") return json({ job_id: "j1" }, 202);
      if (method === "GET" && path === "/jobs/j1") return json({ job_id: "j1", state: "running" });
      if (method === "POST" && path === "/checkpoints/scoping/open" && typeof server.open === "number") {
        return json({ detail: "The server could not open the interview." }, server.open);
      }
      if (method === "POST" && path === "/checkpoints/scoping/open" && server.open === "elsewhere") {
        server.history = OPENING.map((text) => message("agent", text)); // posted by the other tab
        return json({ opened: false, messages: [] });
      }
      if (method === "POST" && path === "/checkpoints/scoping/open") {
        const fresh = server.history.length === 0;
        if (fresh) server.history = OPENING.map((text) => message("agent", text));
        return json({ opened: fresh, messages: fresh ? OPENING : [] });
      }
      if (method === "POST" && path === "/checkpoints/scoping/confirm") {
        if (typeof server.confirm === "number") return json({ detail: "The review is busy." }, server.confirm);
        server.history = [...server.history, message("user", "Yes, that's right."), message("agent", server.confirm)];
        server.pending = false;
        return json({ question: server.confirm });
      }
      if (method === "POST" && path === "/checkpoints/scoping/talk" && body.edit) {
        if (typeof server.confirm === "number") return json({ detail: "there is no answer of yours at that time to change" }, 422);
        // the chat as the server shows it: the answer's new wording, a note, the agent's reply
        server.history = [
          ...server.history.map((m) => (m.time === body.edit ? { ...m, text: body.text, edited_from: m.text } : m)),
          message("user", `I changed my earlier answer “x” to: “${body.text}”`, { time: "2026-12-25T00:09:00Z" }),
          message("agent", "A NIST report, then. Is that right?", { time: "2026-12-25T00:09:01Z" }),
        ];
        return json({ ok: true, reply: "A NIST report, then. Is that right?", understanding: [], ready: false, pending: "Main question?", questions_asked: 2, question_limit: 10, stop_reason: "completed", reason: null, cost_usd: 0 });
      }
      if (method === "POST" && path === "/checkpoints/scoping/talk") {
        await server.hold;
        server.history = [...server.history, message("user", body.text), message("agent", "A NIST report. Is that right?")];
        server.pending = true;
        return json({ ok: true, reply: "A NIST report. Is that right?", understanding: [], ready: false, pending: "Main question?", questions_asked: 2, question_limit: 10, stop_reason: "completed", reason: null, cost_usd: 0 });
      }
      return json({ detail: `not in this test: ${method} ${path}` }, 404);
    }),
  );
}

beforeEach(() => {
  server = { history: [], checkpoint: "scoping", status: "not_started", pending: false, confirm: "Main question?", calls: [] };
  stub();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks(); // the scrollHeight spy of one test, even when that test fails
});

const opens = () => server.calls.filter((c) => c.path === "/checkpoints/scoping/open");
const chat = () => screen.findByRole("complementary", { name: "Project chat" });

describe("the scoping interview in the chat (H9-1d5)", () => {
  it("opens a fresh scoping chat with the agent's first question, once", async () => {
    render(<ChatPanel slug="demo" person="dana" />);
    expect(await screen.findByText(OPENING[1])).toBeInTheDocument();
    expect(screen.getByText(OPENING[0])).toBeInTheDocument();
    expect(opens()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument(); // nothing is held
  });

  it.each([
    ["a chat that has messages", () => (server.history = [message("user", "Hello")])],
    ["a draft under way", () => (server.status = "drafting")],
    ["a draft awaiting review", () => (server.status = "awaiting_review")],
    ["a later stage", () => (server.checkpoint = "gather.upload")],
  ])("does not ask to open %s", async (_name, arrange) => {
    arrange();
    render(<ChatPanel slug="demo" person="dana" viewing="scoping" />);
    await chat();
    await waitFor(() => expect(server.calls.some((c) => c.path === "/chat")).toBe(true));
    await new Promise((done) => setTimeout(done, 20));
    expect(opens()).toHaveLength(0);
  });

  it("does not ask to open for a read-only member", async () => {
    render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" person="rita" />
      </CanWrite.Provider>,
    );
    await chat();
    await new Promise((done) => setTimeout(done, 20));
    expect(opens()).toHaveLength(0);
  });

  it("offers yes and not quite under a restatement, and yes brings the held question", async () => {
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    render(<ChatPanel slug="demo" person="dana" />);
    const yes = await screen.findByRole("button", { name: "Yes, that's right" });
    expect(screen.getByRole("button", { name: "Not quite" })).toBeInTheDocument();
    await userEvent.click(yes);
    expect(await screen.findByText("Main question?")).toBeInTheDocument();
    expect(screen.getByText("Yes, that's right.")).toBeInTheDocument(); // the person's yes, as theirs
    const confirms = server.calls.filter((c) => c.path === "/checkpoints/scoping/confirm");
    expect(confirms).toEqual([{ method: "POST", path: "/checkpoints/scoping/confirm", body: { by: "dana" } }]);
    expect(server.calls.some((c) => c.path === "/checkpoints/scoping/talk")).toBe(false); // no model call
    await waitFor(() => expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument());
  });

  it("puts the cursor in the message box on not quite, and changes nothing", async () => {
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    render(<ChatPanel slug="demo" person="dana" />);
    const before = () => server.calls.filter((c) => c.method !== "GET").length;
    const writes = before();
    await userEvent.click(await screen.findByRole("button", { name: "Not quite" }));
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus();
    expect(before()).toBe(writes);
    expect(screen.getByRole("button", { name: "Yes, that's right" })).toBeInTheDocument(); // still offered
  });

  it("hides the buttons while a reply is awaited, and shows them again for the new restatement", async () => {
    // review of #725, R1-1: a question is held, the person types a correction, the reply is slow
    let answer = () => {};
    server.hold = new Promise<void>((resolve) => (answer = resolve));
    server.history = [message("user", "For NIST."), message("agent", "A blog post. Is that right?")];
    server.pending = true;
    render(<ChatPanel slug="demo" person="dana" />);
    expect(await screen.findByRole("button", { name: "Yes, that's right" })).toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "No, a NIST report.{Enter}");
    expect(await screen.findByTestId("running")).toHaveTextContent("Reading your message…");
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Not quite" })).not.toBeInTheDocument();
    answer();
    expect(await screen.findByText("A NIST report. Is that right?")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Yes, that's right" })).toBeInTheDocument();
  });

  it("hides the buttons while a draft is running, though a question is still held", async () => {
    // review of #725, R1-1: nothing is typed, so only the running job hides them
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByRole("button", { name: "Yes, that's right" });
    await userEvent.click(screen.getByRole("button", { name: "Draft the protocol" }));
    expect(await screen.findByTestId("running")).toHaveTextContent("Drafting the protocol…");
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument();
  });

  it("starts a draft's wait with no steps from the reply before it (#1068 R1-1)", async () => {
    let answer = () => {};
    server.hold = new Promise<void>((resolve) => (answer = resolve));
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByRole("button", { name: "Yes, that's right" });
    await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "Yes, for NIST.{Enter}");
    await screen.findByTestId("running");
    act(() => FakeEventSource.emit("tool.call", JSON.stringify({ kind: "tool.call", data: { tool: "read_brief", ok: true } })));
    expect(await screen.findByText("Read the brief")).toBeInTheDocument();
    answer();
    await waitFor(() => expect(screen.queryByTestId("running")).toBeNull());
    await userEvent.click(await screen.findByRole("button", { name: "Draft the protocol" }));
    expect(await screen.findByTestId("running")).toHaveTextContent("Drafting the protocol…");
    expect(screen.queryByText("Read the brief")).toBeNull();
  });

  it("says why the interview could not be opened, but not for a server without the route", async () => {
    // review of #725, R1-2
    server.open = 500;
    const { unmount } = render(<ChatPanel slug="demo" person="dana" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The server could not open the interview.");
    unmount();
    server.open = 404;
    server.calls = [];
    render(<ChatPanel slug="demo" person="dana" />);
    await waitFor(() => expect(opens()).toHaveLength(1));
    await new Promise((done) => setTimeout(done, 20));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the opening another tab posted just before this one asked", async () => {
    // review of #725, R1-3: the server answers opened: false; the chat is read again anyway
    server.open = "elsewhere";
    render(<ChatPanel slug="demo" person="dana" />);
    expect(await screen.findByText(OPENING[1])).toBeInTheDocument();
    expect(opens()).toHaveLength(1);
  });

  it("scrolls to the buttons when they arrive after the messages", async () => {
    // review of #725, R1-4: the held question comes from another read than the history
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.querySelectorAll("li").length * 100; // each item 100px tall
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByRole("button", { name: "Yes, that's right" });
    const list = screen.getByRole("list");
    await waitFor(() => expect(list.scrollTop).toBe(300)); // two messages and the buttons
  });

  it("shows the buttons after a turn that holds a question", async () => {
    server.history = OPENING.map((text) => message("agent", text));
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByText(OPENING[1]);
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "For NIST.{Enter}");
    expect(await screen.findByText("A NIST report. Is that right?")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Yes, that's right" })).toBeInTheDocument();
  });

  it("offers a read-only member no yes, and shows a refusal without losing the buttons", async () => {
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    const { unmount } = render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" person="rita" />
      </CanWrite.Provider>,
    );
    expect(await screen.findByText("A NIST report. Is that right?")).toBeInTheDocument();
    // the yes needs the outline's answer (pending), asked for once the status has loaded: only
    // after it has come is the button's absence worth anything
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith("/understanding"))).toBe(true));
    await act(async () => {});
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument();
    unmount();
    server.confirm = 409;
    render(<ChatPanel slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Yes, that's right" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The review is busy.");
    expect(screen.getByRole("button", { name: "Yes, that's right" })).toBeEnabled();
  });

  it("shows the person's words under a restatement, and why and an example under a question", async () => {
    server.history = [
      message("user", "I want to check what has been done."),
      message("agent", "You want a field map. Is that right?", { quote: "check what has been done" }),
      message("user", "Yes, that's right."),
      message("agent", "What should the review answer?", { why: "The questions decide what each paper is read for.", example: "How do agents break rules?" }),
      message("agent", "Plain message.", { quote: null, why: null, example: null }),
    ];
    render(<ChatPanel slug="demo" person="dana" />);
    const panel = await chat();
    const items = await within(panel).findAllByRole("listitem");
    const restated = items.find((li) => li.textContent?.includes("You want a field map."))!;
    expect(restated).toHaveTextContent("You said: “check what has been done”");
    const asked = items.find((li) => li.textContent?.includes("What should the review answer?"))!;
    expect(asked).toHaveTextContent("Why I ask: The questions decide what each paper is read for.");
    expect(asked).toHaveTextContent("For example: How do agents break rules?");
    const plain = items.find((li) => li.textContent?.includes("Plain message."))!;
    expect(plain.querySelectorAll("p")).toHaveLength(1); // nothing empty beside the text
    expect(plain).not.toHaveTextContent("You said");
  });

  // ---- H9-1d6: rewording an earlier answer ----------------------------------------------------

  const TALKED = () => [
    message("agent", OPENING[1], { time: "2026-12-25T00:00:01Z" }),
    message("user", "A blog post.", { time: "2026-12-25T00:01:00Z" }),
    message("agent", "A blog post. Is that right?", { time: "2026-12-25T00:01:01Z" }),
    message("user", "Yes, that's right.", { time: "2026-12-25T00:02:00Z" }),
    message("agent", "Main question?", { time: "2026-12-25T00:02:01Z" }),
  ];

  it("rewords an earlier answer with its time and the person's name, and shows it as edited", async () => {
    server.history = TALKED();
    render(<ChatPanel slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" })); // the one answer that can change
    const form = screen.getByRole("form", { name: "Change this answer" });
    const box = within(form).getByRole("textbox", { name: "Your answer" });
    expect(box).toHaveValue("A blog post.");
    expect(within(form).getByRole("button", { name: "Save" })).toBeDisabled(); // nothing changed yet
    await userEvent.clear(box);
    await userEvent.type(box, "A NIST report.");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("A NIST report, then. Is that right?")).toBeInTheDocument();
    const talks = server.calls.filter((c) => c.path === "/checkpoints/scoping/talk");
    expect(talks.map((c) => c.body)).toEqual([{ text: "A NIST report.", edit: "2026-12-25T00:01:00Z", by: "dana" }]);
    const edited = screen.getByText("edited");
    expect(edited).toHaveAttribute("title", "First: A blog post.");
    expect(edited.closest("li")).toHaveTextContent("A NIST report.");
    expect(screen.queryByRole("form", { name: "Change this answer" })).not.toBeInTheDocument();
  });

  it("holds Save on a reworded answer, which the agent would reply to, without a model connection (#995)", async () => {
    server.history = TALKED();
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <ChatPanel slug="demo" person="dana" />
      </RunHeld.Provider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Edit" })); // opening the form calls no model
    const form = screen.getByRole("form", { name: "Change this answer" });
    const box = within(form).getByRole("textbox", { name: "Your answer" });
    await userEvent.clear(box);
    await userEvent.type(box, "A NIST report.{Enter}");
    expect(within(form).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(server.calls.filter((c) => c.path === "/checkpoints/scoping/talk")).toEqual([]);
  });

  it("offers Edit only under the person's own answers in the interview", async () => {
    server.history = [
      ...TALKED(),
      message("user", "I changed my earlier answer “x” to: “y”", { time: "2026-12-25T00:03:00Z" }),
      message("user", "From another stage.", { stage: "gather", time: "2026-12-25T00:04:00Z" }),
    ];
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByText("Main question?");
    const buttons = screen.getAllByRole("button", { name: "Edit" });
    expect(buttons).toHaveLength(1); // not the yes, the note about an edit, the agent's, or another stage's
    expect(buttons[0].closest("li")).toHaveTextContent("A blog post.");
  });

  it("offers no Edit to a read-only member, or once a draft awaits review", async () => {
    server.history = TALKED();
    const readOnly = render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" person="rita" />
      </CanWrite.Provider>,
    );
    await screen.findByText("Main question?");
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    readOnly.unmount();
    server.status = "awaiting_review";
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByText("Main question?");
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });

  it("leaves the answer as it was on Cancel, and keeps the wording on a refusal", async () => {
    server.history = TALKED();
    render(<ChatPanel slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your answer" }), " More.");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(server.calls.some((c) => c.path === "/checkpoints/scoping/talk")).toBe(false);
    expect(screen.getByText("A blog post.")).toBeInTheDocument();
    server.confirm = 422; // the server refuses the edit
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your answer" }), " More.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no answer of yours at that time");
    expect(screen.getByRole("textbox", { name: "Your answer" })).toHaveValue("A blog post. More.");
  });
});
