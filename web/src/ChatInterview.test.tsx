// The scoping interview in the chat (H9-1d5): the chat opens itself, the person agrees with a
// restatement by a button, and messages show what they rest on.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CanWrite } from "./access";
import ChatPanel from "./ChatPanel";
import type { ChatMessage } from "./api";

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
      if (method === "POST" && path === "/checkpoints/scoping/talk") {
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
afterEach(() => vi.unstubAllGlobals());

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

  it("shows the buttons after a turn that holds a question, not while the reply is awaited", async () => {
    server.history = OPENING.map((text) => message("agent", text));
    render(<ChatPanel slug="demo" person="dana" />);
    await screen.findByText(OPENING[1]);
    expect(screen.queryByRole("button", { name: "Yes, that's right" })).not.toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "Message" }), "For NIST.{Enter}");
    expect(await screen.findByText("A NIST report. Is that right?")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Yes, that's right" })).toBeInTheDocument();
  });

  it("needs a name to say yes, and shows a refusal without losing the buttons", async () => {
    server.history = [message("user", "For NIST."), message("agent", "A NIST report. Is that right?")];
    server.pending = true;
    const { unmount } = render(<ChatPanel slug="demo" person="" />);
    expect(await screen.findByRole("button", { name: "Yes, that's right" })).toBeDisabled();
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
});
