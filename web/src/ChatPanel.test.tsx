import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "./ChatPanel";
import type { ChatMessage } from "./api";
import { FakeEventSource } from "./setupTests";

function message(role: ChatMessage["role"], text: string): ChatMessage {
  return { role, text, stage: "scoping", time: "2026-10-19T00:00:00Z" };
}

let history: ChatMessage[] = [];
let attachments: { name: string; chars: number }[] = [];
let posted: unknown[] = [];
let checkpoint = "gather";
let stageStatus = "not_started";
let opens = 0;
let openPosts = true; // false: the server posts no opening question (an older server, or a failure)
const OPENING = "First: what will this review feed into, and who will read it?";

let reviewConfig: { runtime: string | null; model: string | null; databases: string[] | null } = {
  runtime: null,
  model: null,
  databases: null,
};

function stub(reply: (text: string) => [number, unknown]) {
  posted = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/projects/demo") && (init?.method ?? "GET") === "GET") {
        return new Response(
          JSON.stringify({ checkpoint, status: stageStatus, slug: "demo", name: "Demo", review_type: "scoping", settings_bundle: "scoping", protocol_version: 0, done: false, papers: 0, decisions: 0, answers: 0, spent_usd: 0, send_back_notes: [] }),
          { status: 200 },
        );
      }
      if (url === "/api/projects/demo/config") {
        return new Response(JSON.stringify(reviewConfig), { status: 200 });
      }
      if (url === "/api/projects/demo/attachments") {
        return new Response(JSON.stringify({ attachments }), { status: 200 });
      }
      if (url === "/api/projects/demo/checkpoints/scoping/open") {
        opens += 1;
        const fresh =
          openPosts && !history.some((m) => m.role === "user") && !history.some((m) => m.text === OPENING);
        if (fresh) history = [...history, message("agent", OPENING)];
        return new Response(JSON.stringify({ opened: fresh, messages: fresh ? [OPENING] : [] }), { status: 200 });
      }
      if ((init?.method ?? "GET") === "POST" && url.endsWith("/chat")) {
        const body = JSON.parse(String(init?.body));
        posted.push(body);
        history = [...history, message("user", body.text)];
        const [code, data] = reply(body.text);
        return new Response(JSON.stringify(data), { status: code });
      }
      expect(url).toBe("/api/projects/demo/chat");
      return new Response(JSON.stringify({ messages: history }), { status: 200 });
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  history = [];
  attachments = [];
  checkpoint = "gather";
  stageStatus = "not_started";
  opens = 0;
  openPosts = true;
});

async function openChat() {
  await userEvent.click(await screen.findByRole("button", { name: /^Open chat/ }));
}

describe("ChatPanel", () => {
  it("shows the chat, sends a message and shows the reply", async () => {
    history = [message("user", "hello"), message("agent", "Hi.")];
    stub(() => {
      history = [...history, message("agent", "Scoping is next.")];
      return [200, { ok: true, reply: "Scoping is next.", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }];
    });
    render(<ChatPanel slug="demo" />);
    await openChat();
    expect(await screen.findByText("Hi.")).toBeInTheDocument();
    const send = screen.getByRole("button", { name: "Send" });
    expect(send).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Message"), "where are we?");
    await userEvent.click(send);
    expect(await screen.findByText("Scoping is next.")).toBeInTheDocument();
    expect(posted).toEqual([{ text: "where are we?" }]);
    expect(screen.getByLabelText("Message")).toHaveValue("");
  });

  it("shows a proposed command without running it", async () => {
    stub(() => [
      200,
      {
        ok: true,
        reply: "I can draft it again.",
        proposed: { kind: "run", checkpoint: "scoping", text: "add cost", command: "literate run demo scoping --request='add cost'" },
        stop_reason: "completed",
        reason: null,
        cost_usd: 0,
      },
    ]);
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "redo it with cost");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByTestId("proposed")).toHaveTextContent(
      "literate run demo scoping --request='add cost'",
    );
    expect(posted).toHaveLength(1); // nothing else was called: the person runs the command
  });

  it("shows a failed turn's reason and the API's refusal", async () => {
    stub((text) =>
      text === "busy"
        ? [409, { detail: "a scoping run is in progress for 'demo'; wait for it" }]
        : [200, { ok: false, reply: null, proposed: null, stop_reason: "error", reason: "error: HTTP 500", cost_usd: 0 }],
    );
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "hello");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not answer: error: HTTP 500");
    await userEvent.type(screen.getByLabelText("Message"), "busy");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("in progress"));
  });

  it("reloads on agent runs and stops listening when closed", async () => {
    stub(() => [200, {}]);
    const { unmount } = render(<ChatPanel slug="demo" />);
    await openChat();
    await screen.findByRole("button", { name: "Send" });
    expect(FakeEventSource.instances[0].url).toBe("/api/projects/demo/events?new_only=true");
    history = [message("agent", "A late reply.")];
    act(() => FakeEventSource.emit("agent.run"));
    expect(await screen.findByText("A late reply.")).toBeInTheDocument();
    unmount();
    expect(FakeEventSource.instances.every((s) => s.closed)).toBe(true);
  });

  it("re-reads when the stream opens, for anything recorded before it started", async () => {
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    await openChat();
    await screen.findByRole("button", { name: "Send" });
    history = [message("agent", "Recorded while the page was loading.")];
    act(() => FakeEventSource.open());
    expect(await screen.findByText("Recorded while the page was loading.")).toBeInTheDocument();
  });

  it("drafts the protocol on request and then offers to revise it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    checkpoint = "scoping";
    let polls = 0;
    stub(() => [202, { job_id: "job-0001" }]);
    const fetchMock = vi.mocked(globalThis.fetch);
    fetchMock.mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (String(url).endsWith("/projects/demo") && method === "GET") {
        return new Response(
          JSON.stringify({ checkpoint: "scoping", status: stageStatus, slug: "demo", name: "Demo", review_type: "scoping", settings_bundle: "scoping", protocol_version: 0, done: false, papers: 0, decisions: 0, answers: 0, spent_usd: 0, send_back_notes: [] }),
          { status: 200 },
        );
      }
      if (method === "POST" && String(url).endsWith("/scoping/run")) {
        posted.push(JSON.parse(String(init?.body)));
        stageStatus = "drafting";
        return new Response(JSON.stringify({ job_id: "job-0001" }), { status: 202 });
      }
      if (String(url).endsWith("/jobs/job-0001")) {
        polls += 1;
        if (polls < 2) return new Response(JSON.stringify({ job_id: "job-0001", state: "running" }), { status: 200 });
        stageStatus = "awaiting_review";
        history = [message("user", "whole books"), message("agent", "Should multimodal documents count?")];
        return new Response(JSON.stringify({ job_id: "job-0001", state: "done", result: { ok: true, stop_reason: "completed", protocol_version: 1, reason: null, cost_usd: 0 } }), { status: 200 });
      }
      return new Response(JSON.stringify({ messages: history }), { status: 200 });
    });
    render(<ChatPanel slug="demo" />);
    await screen.findByPlaceholderText("Say what this review should cover, or answer the agent");
    await userEvent.type(screen.getByLabelText("Message"), "whole books");
    await userEvent.click(screen.getByRole("button", { name: "Draft the protocol" }));
    expect(await screen.findByTestId("running")).toBeInTheDocument();
    expect(posted).toEqual([{ request: "whole books" }]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(await screen.findByText("Should multimodal documents count?")).toBeInTheDocument();
    expect(screen.queryByTestId("running")).not.toBeInTheDocument();
    expect(screen.getByText(/Ask for changes and the agent revises the draft/)).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("sits beside the protocol at scoping, with no launcher or close button", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toHaveClass("docked");
    expect(screen.queryByRole("button", { name: /Open chat/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Close chat" })).not.toBeInTheDocument();
  });

  it.each([
    ["the review has moved past scoping", "filter"],
    ["the review has not reached scoping", "project"],
  ])("is docked on the Scoping page when %s", async (_why, at) => {
    checkpoint = at;
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="scoping" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toHaveClass("docked");
  });

  it("is a widget on other pages, even while scoping is current", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByRole("button", { name: /Open chat|Chat/ })).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Project chat" })).not.toBeInTheDocument();
  });

  it("explores directions from the scoping chat with the message as the request", async () => {
    checkpoint = "scoping";
    const calls: { url: string; body: unknown }[] = [];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/scoping/explore")) {
        calls.push({ url: String(url), body: JSON.parse(String(init?.body)) });
        return new Response(JSON.stringify({ job_id: "job-9" }), { status: 202 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await userEvent.type(await screen.findByLabelText("Message"), "chatbots and students");
    await userEvent.click(screen.getByRole("button", { name: "Explore" }));
    expect(calls).toEqual([{ url: "/api/projects/demo/checkpoints/scoping/explore", body: { request: "chatbots and students" } }]);
    expect(await screen.findByText("Exploring directions…")).toBeInTheDocument();
  });

  it("says when exploring failed", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      const u = String(url);
      if (u.endsWith("/scoping/explore")) return new Response(JSON.stringify({ job_id: "job-7" }), { status: 202 });
      if (u.endsWith("/jobs/job-7")) {
        return new Response(JSON.stringify({ job_id: "job-7", state: "done", result: { ok: false, stop_reason: "budget", reason: "the budget would be passed" } }), { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await userEvent.click(await screen.findByRole("button", { name: "Explore" }));
    expect(await screen.findByText("Exploring directions failed: the budget would be passed", {}, { timeout: 4000 })).toBeInTheDocument();
  });

  it("offers example requests in an empty scoping chat, filling the message without sending it", async () => {
    checkpoint = "scoping";
    openPosts = false; // with no opening question the chat stays empty and shows the examples
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    const examples = await screen.findAllByRole("button", { name: /review|LLMs|nurses|misinformation/i });
    await userEvent.click(examples[0]);
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).not.toBe("");
    expect(posted).toEqual([]);
  });

  it("is a widget at scoping while another stage is being looked at", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    await openChat();
    expect(screen.getByRole("complementary", { name: "Project chat" })).toHaveClass("widget");
    expect(screen.getByPlaceholderText("Say what this review should cover, or answer the agent")).toBeInTheDocument();
  });

  it("is a closed widget elsewhere that counts new messages and closes again", async () => {
    history = [message("agent", "Hi.")];
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    expect(await screen.findByRole("button", { name: "Open chat" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Message")).not.toBeInTheDocument();
    history = [...history, message("agent", "A new reply.")];
    act(() => FakeEventSource.emit("agent.run"));
    expect(await screen.findByRole("button", { name: "Open chat, 1 new" })).toBeInTheDocument();
    await openChat();
    expect(screen.getByRole("complementary", { name: "Project chat" })).toHaveClass("widget");
    expect(screen.getByText("Hi.")).toBeInTheDocument();
    expect(screen.getByText("A new reply.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Close chat" }));
    expect(screen.getByRole("button", { name: "Open chat" })).toBeInTheDocument();
    await openChat();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Open chat" })).toBeInTheDocument();
  });

  it("names the agent chosen in the review's configuration; the server applies it", async () => {
    reviewConfig = { runtime: "codex", model: "gpt-5", databases: null };
    stub(() => [200, { ok: true, reply: "ok", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }]);
    render(<ChatPanel slug="demo" />);
    await openChat();
    expect(await screen.findByText("Agent: Codex CLI · gpt-5")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "hi{Enter}");
    await waitFor(() => expect(posted).toEqual([{ text: "hi" }]));
    reviewConfig = { runtime: null, model: null, databases: null };
  });

  it("sends on Enter and keeps Shift+Enter for a new line", async () => {
    stub(() => [200, { ok: true, reply: "ok", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }]);
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "one{Shift>}{Enter}{/Shift}two{Enter}");
    await waitFor(() => expect(posted).toEqual([{ text: "one\ntwo" }]));
  });

  it("attaches documents in the scoping chat and removes one", async () => {
    checkpoint = "scoping";
    attachments = [{ name: "notes.md", chars: 420 }];
    const sent: { method: string; url: string; body: unknown }[] = [];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      const method = init?.method ?? "GET";
      if (path.includes("/attachments/")) {
        sent.push({ method, url: path, body: init?.body });
        if (path.includes("scan.pdf")) {
          return new Response(JSON.stringify({ detail: "scan.pdf has no text to read" }), { status: 422 });
        }
        if (method === "DELETE") return new Response(JSON.stringify({ removed: "notes.md" }), { status: 200 });
        return new Response(JSON.stringify({ name: "proposal.pdf", chars: 12345 }), { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    const list = await screen.findByRole("list", { name: "Attached documents" });
    expect(list).toHaveTextContent("notes.md");
    const proposal = new File(["%PDF"], "proposal.pdf", { type: "application/pdf" });
    const scan = new File(["%PDF"], "scan.pdf", { type: "application/pdf" });
    await userEvent.upload(screen.getByLabelText("Documents to attach"), [proposal, scan]);
    expect(await screen.findByText("12k chars")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Not attached: scan.pdf has no text to read");
    expect(sent[0]).toEqual({
      method: "PUT",
      url: "/api/projects/demo/attachments/proposal.pdf?by=dana",
      body: proposal,
    });
    await userEvent.click(screen.getByRole("button", { name: "Remove notes.md" }));
    await waitFor(() => expect(screen.getByRole("list", { name: "Attached documents" })).not.toHaveTextContent("notes.md"));
    expect(sent.at(-1)).toMatchObject({ method: "DELETE", url: "/api/projects/demo/attachments/notes.md?by=dana" });
  });

  it("needs a name to attach, and offers it only beside the Scoping page", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person=" " />);
    const button = await screen.findByRole("button", { name: "Attach documents" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "Enter your name above to attach documents");
    unmount();
    render(<ChatPanel slug="demo" viewing="gather" person="dana" />);
    await openChat();
    expect(screen.queryByRole("button", { name: "Attach documents" })).not.toBeInTheDocument();
  });

  it("keeps the chip and says why when removing fails", async () => {
    checkpoint = "scoping";
    attachments = [{ name: "notes.md", chars: 42 }];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (init?.method === "DELETE") {
        return new Response(JSON.stringify({ detail: "the project is busy with a run" }), { status: 409 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove notes.md" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("the project is busy with a run");
    expect(screen.getByRole("list", { name: "Attached documents" })).toHaveTextContent("notes.md");
  });

  it("interviews before the draft: Send talks, and Draft the protocol leads once the agent is ready", async () => {
    checkpoint = "scoping";
    const talked: unknown[] = [];
    let ready = false;
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      if (path.endsWith("/scoping/understanding")) {
        return new Response(JSON.stringify({ understanding: [], ready }), { status: 200 });
      }
      if (path.endsWith("/scoping/talk")) {
        const body = JSON.parse(String(init?.body));
        talked.push(body);
        ready = true;
        history = [...history, message("user", body.text), message("agent", "Shall I draft it now?")];
        return new Response(
          JSON.stringify({ ok: true, reply: "Shall I draft it now?", understanding: [], ready: true, stop_reason: "completed", reason: null, cost_usd: 0 }),
          { status: 200 },
        );
      }
      if (path.endsWith("/scoping/run")) throw new Error("must not draft");
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByText(/It asks what it needs, then drafts the protocol when you say so/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Draft the protocol" })).toHaveClass("secondary");
    await userEvent.type(screen.getByLabelText("Message"), "2020 to date, every dataset");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Shall I draft it now?")).toBeInTheDocument();
    expect(talked).toEqual([{ text: "2020 to date, every dataset" }]);
    expect(posted).toEqual([]); // the general chat was not used
    await waitFor(() => expect(screen.getByRole("button", { name: "Draft the protocol" })).not.toHaveClass("secondary"));
    // the agent has enough: the draft can start from the chat itself
    expect(screen.getByRole("button", { name: "Draft the protocol now" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toHaveClass("secondary");
  });

  it("revises a draft awaiting review from a message, with the person's name", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    const revised: unknown[] = [];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      if (path.endsWith("/scoping/revise")) {
        revised.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ job_id: "job-0002" }), { status: 202 });
      }
      if (path.endsWith("/jobs/job-0002")) {
        return new Response(JSON.stringify({ job_id: "job-0002", state: "running" }), { status: 200 });
      }
      return base(url as string, init);
    });
    const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person="" />);
    await userEvent.type(await screen.findByLabelText("Message"), "Add 2019");
    expect(screen.getByRole("button", { name: "Ask for changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Ask for changes" })).toHaveAttribute(
      "title",
      "Enter your name above to ask for changes",
    );
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("alert")).toHaveTextContent("Enter your name above to ask for changes to the draft.");
    expect(revised).toEqual([]);
    unmount();
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByPlaceholderText("What should change in the draft?")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Draft the protocol" })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "Add 2019");
    await userEvent.click(screen.getByRole("button", { name: "Ask for changes" }));
    expect(await screen.findByText("Revising the draft…")).toBeInTheDocument();
    expect(revised).toEqual([{ by: "dana", text: "Add 2019" }]);
  });

  it("gives the text back when an interview turn is refused", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url).endsWith("/scoping/talk")) {
        return new Response(JSON.stringify({ detail: "the project is busy with a run" }), { status: 409 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Message"), "2020 to date");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("the project is busy with a run");
    expect(screen.getByLabelText("Message")).toHaveValue("2020 to date");
    await waitFor(() => expect(screen.queryByText("2020 to date", { selector: "p" })).not.toBeInTheDocument());
  });

  it("opens a fresh scoping chat with the agent's first question, once", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByText(OPENING)).toBeInTheDocument();
    expect(opens).toBe(1);
    unmount();
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByText(OPENING)).toBeInTheDocument();
    expect(screen.getAllByText(OPENING)).toHaveLength(1); // the server posts it at most once
  });

  it("does not ask for the opening question outside a fresh scoping", async () => {
    for (const [where, state] of [
      ["scoping", "awaiting_review"],
      ["gather.upload", "not_started"],
    ] as const) {
      checkpoint = where;
      stageStatus = state;
      opens = 0;
      stub(() => [200, {}]);
      const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
      await screen.findByRole("region", { name: /chat/i }).catch(() => null);
      await waitFor(() => expect(opens).toBe(0));
      unmount();
    }
  });

  it("waits for a yes before the next question, and Not quite asks for the correction in the chat", async () => {
    checkpoint = "scoping";
    const answer = { ...message("user", "A blog post."), time: "2026-12-13T10:00:00Z" };
    history = [
      message("agent", "What will it feed into?"),
      answer,
      { ...message("agent", "A blog post. Is that right?"), quote: "A blog post" },
    ];
    let pending = true;
    const talked: unknown[] = [];
    let confirms = 0;
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      if (path.endsWith("/scoping/understanding")) {
        return new Response(JSON.stringify({ understanding: [], ready: false, pending }), { status: 200 });
      }
      if (path.endsWith("/scoping/confirm")) {
        confirms += 1;
        pending = false;
        history = [
          ...history,
          {
            ...message("agent", "What is the main question?"),
            why: "It decides what every paper is read for.",
            example: "How do agents switch?",
          },
        ];
        return new Response(JSON.stringify({ question: "What is the main question?" }), { status: 200 });
      }
      if (path.endsWith("/scoping/talk")) {
        const body = JSON.parse(String(init?.body));
        talked.push(body);
        history = [...history, message("user", body.text), message("agent", "A NIST report. Is that right?")];
        return new Response(
          JSON.stringify({ ok: true, reply: "A NIST report. Is that right?", pending: "Main question?", understanding: [], ready: false, stop_reason: "completed", reason: null, cost_usd: 0 }),
          { status: 200 },
        );
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByRole("group", { name: "Did the agent get it right?" })).toBeInTheDocument();
    // the restatement shows the person's own words it rests on
    expect(screen.getByText("You said").closest("blockquote")).toHaveTextContent("You said“A blog post”");
    // Not quite: the message box asks what to change, and the correction is an ordinary message
    await userEvent.click(screen.getByRole("button", { name: "Not quite" }));
    const box = screen.getByLabelText("Message");
    expect(box).toHaveFocus();
    expect(box).toHaveAttribute("placeholder", expect.stringMatching(/got wrong/));
    await userEvent.type(box, "No, a NIST report.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("A NIST report. Is that right?")).toBeInTheDocument();
    expect(talked).toEqual([{ text: "No, a NIST report." }]);
    expect(screen.getByText("A blog post.")).toBeInTheDocument(); // nothing is rewound
    // yes: the held question comes next, and the buttons go
    await userEvent.click(await screen.findByRole("button", { name: "Yes, that's right" }));
    expect(await screen.findByText("What is the main question?")).toBeInTheDocument();
    expect(screen.getByText("It decides what every paper is read for.")).toBeInTheDocument();
    expect(screen.getByText(/“How do agents switch\?”/)).toBeInTheDocument();
    expect(confirms).toBe(1);
    await waitFor(() => expect(screen.queryByRole("group", { name: "Did the agent get it right?" })).not.toBeInTheDocument());
  });

  it("changes an earlier answer in place and the conversation goes on", async () => {
    checkpoint = "scoping";
    const first = { ...message("user", "A blog post."), time: "2026-12-13T10:00:00Z" };
    history = [message("agent", "What will it feed into?"), first, message("agent", "Which agents?")];
    const talked: unknown[] = [];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      if (path.endsWith("/scoping/talk")) {
        const body = JSON.parse(String(init?.body));
        talked.push(body);
        history = [
          history[0],
          { ...first, text: body.text, edited_from: "A blog post." },
          history[2],
          message("user", `I changed an earlier answer to: “${body.text}”`),
          message("agent", "A NIST report, then. Which agents?"),
        ];
        return new Response(
          JSON.stringify({ ok: true, reply: "A NIST report, then. Which agents?", pending: null, understanding: [], ready: false, stop_reason: "completed", reason: null, cost_usd: 0 }),
          { status: 200 },
        );
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByText("A blog post.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Edit" }));
    const box = screen.getByLabelText("Change your answer");
    expect(box).toHaveValue("A blog post.");
    await userEvent.clear(box);
    await userEvent.type(box, "A NIST report.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("A NIST report, then. Which agents?")).toBeInTheDocument();
    expect(talked).toEqual([{ text: "A NIST report.", edit: "2026-12-13T10:00:00Z" }]);
    // the answer shows its new wording, marked edited; everything after it is still there
    expect(screen.getByText("A NIST report.")).toBeInTheDocument();
    expect(screen.getByText("edited")).toHaveAttribute("title", "First answer: A blog post.");
    expect(screen.getByText("Which agents?")).toBeInTheDocument();
    // the note about the change cannot itself be edited
    expect(screen.getAllByRole("button", { name: "Edit" })).toHaveLength(1);
  });

  it("minimizes the chat beside the Scoping page to the Chat button, and docks it again", async () => {
    localStorage.clear();
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Minimize" }));
    expect(screen.queryByRole("complementary", { name: "Project chat" })).not.toBeInTheDocument();
    unmount();
    // remembered: still minimized next time
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
    const chat = screen.getByRole("complementary", { name: "Project chat" });
    expect(chat).toHaveClass("widget");
    await userEvent.click(screen.getByRole("button", { name: "Dock" }));
    expect(screen.getByRole("complementary", { name: "Project chat" })).toHaveClass("docked");
    localStorage.clear();
  });
});
