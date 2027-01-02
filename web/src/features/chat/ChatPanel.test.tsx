import { act, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CanWrite, OWN_MODEL_NEEDED, OWNER_MUST_CHOOSE, RunHeld } from "../../access";
import ChatPanel from "./ChatPanel";
import type { ChatMessage } from "../../api";
import * as reads from "../../data/reads";
import { FakeEventSource } from "../../setupTests";

function message(role: ChatMessage["role"], text: string): ChatMessage {
  return { role, text, stage: "scoping", time: "2026-10-19T00:00:00Z" };
}

let history: ChatMessage[] = [];
let attachments: { name: string; chars: number }[] = [];
let posted: unknown[] = [];
let checkpoint = "gather";
let stageStatus = "not_started";
let running: { job_id: string; name: string; stage: string } | null = null; // the job the status names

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
          JSON.stringify({ checkpoint, status: stageStatus, slug: "demo", name: "Demo", review_type: "scoping", settings_bundle: "scoping", protocol_version: 0, done: false, papers: 0, decisions: 0, answers: 0, spent_usd: 0, send_back_notes: [], job: running }),
          { status: 200 },
        );
      }
      if (url === "/api/projects/demo/jobs/job-0007") {
        return new Response(JSON.stringify({ job_id: "job-0007", state: running ? "running" : "done", result: null }), { status: 200 });
      }
      if (url === "/api/projects/demo/config") {
        return new Response(JSON.stringify(reviewConfig), { status: 200 });
      }
      if (url === "/api/projects/demo/attachments") {
        return new Response(JSON.stringify({ attachments }), { status: 200 });
      }
      if ((init?.method ?? "GET") === "POST" && url.endsWith("/chat/stream")) {
        const body = JSON.parse(String(init?.body));
        posted.push(body);
        history = [...history, message("user", body.text)];
        const [code, data] = reply(body.text);
        if (code !== 200) return new Response(JSON.stringify(data), { status: code });
        // the reply as the server streams it: its text in two pieces, then the answer (#1088)
        const said = (data as { reply?: string | null }).reply ?? "";
        const half = Math.floor(said.length / 2);
        const lines = [...(said ? [{ text: said.slice(0, half) }, { text: said.slice(half) }] : []), { done: data }];
        return new Response(lines.map((l) => JSON.stringify(l)).join("\n") + "\n", { status: 200 });
      }
      expect(url).toBe("/api/projects/demo/chat");
      return new Response(JSON.stringify({ messages: history }), { status: 200 });
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks(); // a storage made to throw
  localStorage.clear(); // the choice to hide the panel
  history = [];
  attachments = [];
  checkpoint = "gather";
  stageStatus = "not_started";
  running = null;
});

/** The panel, which is shown on every stage unless the person hid it. */
async function openChat() {
  await screen.findByRole("complementary", { name: "Project chat" });
}

/** Bursts of events do not wait for the reads under way, as once their wait is at its limit
 * (BURST_HOLD_MS): the way two reads still come to overlap by events alone (#986). */
function burstsDoNotWait() {
  const spy = vi.spyOn(reads, "reading").mockReturnValue(false);
  return () => spy.mockRestore(); // Vitest calls it after the test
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
    // the streamed bubble may show the text first: wait for the message that stays (#1088)
    await waitFor(() => expect(document.querySelector(".message.streaming")).toBeNull());
    await waitFor(() => expect(screen.getByText("Scoping is next.")).toBeInTheDocument());
    expect(posted).toEqual([{ text: "where are we?" }]);
    expect(screen.getByLabelText("Message")).toHaveValue("");
  });

  it("holds Send, with the reason, when the review has no model connection to run on (#995)", async () => {
    history = [message("agent", "Hi.")];
    stub(() => [500, { detail: "nothing should be sent" }]);
    render(
      <RunHeld.Provider value={OWNER_MUST_CHOOSE}>
        <ChatPanel slug="demo" />
      </RunHeld.Provider>,
    );
    await openChat();
    expect(await screen.findByText(OWNER_MUST_CHOOSE)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "where are we?{Enter}");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(posted).toEqual([]); // Enter does not send either
  });

  it("shows a read-only member the chat but no message box (H12-2b)", async () => {
    history = [message("agent", "Hi.")];
    stub(() => [500, { detail: "not sent" }]);
    render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" />
      </CanWrite.Provider>,
    );
    await openChat();
    expect(await screen.findByText("Hi.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Message" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
    expect(screen.getByText(/read-only: you can read the chat/)).toBeInTheDocument();
  });

  it("shows a proposal with a button, not a terminal command, and acts only on the click (#1084)", async () => {
    checkpoint = "appraisal";
    stub(() => [
      200,
      {
        ok: true,
        reply: "I can draft it again.",
        proposed: { kind: "run", checkpoint: "appraisal", text: "add cost", command: "literate run demo appraisal --request='add cost'" },
        stop_reason: "completed",
        reason: null,
        cost_usd: 0,
      },
    ]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    const ran: unknown[] = [];
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/projects/demo/checkpoints/appraisal/run") {
        ran.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ job_id: "job-0007" }), { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "redo it with cost");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    const card = await screen.findByTestId("proposed");
    expect(card).toHaveTextContent("add cost");
    expect(card).not.toHaveTextContent("literate run");
    expect(card).not.toHaveTextContent(/terminal/i);
    expect(ran).toEqual([]); // nothing runs until the person clicks
    await userEvent.click(within(card).getByRole("button", { name: "Run it" }));
    await waitFor(() => expect(ran).toEqual([{ request: "add cost" }]));
    await waitFor(() => expect(screen.queryByTestId("proposed")).not.toBeInTheDocument());
  });

  it("Not now dismisses a proposal without acting (#1084)", async () => {
    checkpoint = "appraisal";
    stageStatus = "awaiting_review";
    stub(() => [
      200,
      { ok: true, reply: "ok", proposed: { kind: "send_back", checkpoint: "appraisal", text: "stricter", command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "be stricter{Enter}");
    const card = await screen.findByTestId("proposed");
    await userEvent.click(within(card).getByRole("button", { name: "Not now" }));
    expect(screen.queryByTestId("proposed")).not.toBeInTheDocument();
    expect(posted).toHaveLength(1);
  });

  it("at the settings, Start scoping with this approves them and sends the brief to the interview (#1084)", async () => {
    checkpoint = "project";
    stageStatus = "awaiting_review";
    const brief = "the price of obedience";
    stub(() => [
      200,
      { ok: true, reply: "Shall I start?", proposed: { kind: "start_scoping", checkpoint: "project", text: brief, command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    const calls: string[] = [];
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const u = String(url);
      if (u === "/api/projects/demo/checkpoints/project/approve") {
        calls.push(`approve by ${JSON.parse(String(init?.body)).by}`);
        checkpoint = "scoping";
        stageStatus = "not_started";
        return new Response(JSON.stringify({ checkpoint: "scoping", status: "not_started" }), { status: 200 });
      }
      if (u === "/api/projects/demo/checkpoints/scoping/talk") {
        calls.push(`talk: ${JSON.parse(String(init?.body)).text}`);
        return new Response(JSON.stringify({ ok: true, ready: false, pending: null, reply: "What outcomes?" }), { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "reframe it{Enter}");
    const card = await screen.findByTestId("proposed");
    await userEvent.click(within(card).getByRole("button", { name: "Start scoping with this" }));
    await waitFor(() => expect(calls).toEqual(["approve by dana", `talk: ${brief}`]));
    await waitFor(() => expect(screen.queryByTestId("proposed")).not.toBeInTheDocument());
  });

  it("keeps the proposal and says why when the action is refused (#1084)", async () => {
    checkpoint = "project";
    stageStatus = "awaiting_review";
    stub(() => [
      200,
      { ok: true, reply: "ok", proposed: { kind: "start_scoping", checkpoint: "project", text: "", command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/projects/demo/checkpoints/project/approve") {
        return new Response(JSON.stringify({ detail: "Only the owner can start scoping." }), { status: 403 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "go{Enter}");
    const card = await screen.findByTestId("proposed");
    await userEvent.click(within(card).getByRole("button", { name: "Start scoping with this" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can start scoping.");
    expect(screen.getByTestId("proposed")).toBeInTheDocument();
  });

  it("shows a failed turn's reason and the API's refusal", async () => {
    stub((text) =>
      text === "busy"
        ? [409, { detail: "The agent's run is still in progress. Wait for it to finish, then try again." }]
        : [200, { ok: false, reply: null, proposed: null, stop_reason: "error", reason: "error: HTTP 500", cost_usd: 0 }],
    );
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "hello");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("could not answer: error: HTTP 500");
    await userEvent.type(screen.getByLabelText("Message"), "busy");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("still in progress"));
  });

  it("waits on Scoping for a job it did not start, and goes on when that ends (#953)", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    running = { job_id: "job-0007", name: "run scoping", stage: "scoping" };
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await openChat();
    expect(await screen.findByText(/The agent is still writing the draft\./)).toBeInTheDocument();
    expect(screen.queryByText(/The draft is ready/)).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "add cost");
    const ask = screen.getByRole("button", { name: "Ask for changes" });
    for (const button of [ask, screen.getByRole("button", { name: "Explore" }), screen.getByRole("button", { name: "Attach documents" })])
      expect(button).toBeDisabled();
    running = null;
    await waitFor(() => expect(ask).toBeEnabled(), { timeout: 3000 });
    expect(screen.getByText(/The draft is ready/)).toBeInTheDocument();
  });

  it("holds the attachments back during the panel's own run and another's (#953)", async () => {
    checkpoint = "scoping";
    attachments = [{ name: "notes.md", chars: 42 }];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url).endsWith("/checkpoints/scoping/run")) {
        running = { job_id: "job-0007", name: "run scoping", stage: "scoping" };
        return new Response(JSON.stringify({ job_id: "job-0007" }), { status: 202 });
      }
      return base(url as string, init);
    });
    const { unmount } = render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    const both = () => [screen.getByRole("button", { name: "Attach documents" }), screen.getByRole("button", { name: "Remove notes.md" })];
    await screen.findByRole("button", { name: "Remove notes.md" });
    for (const button of both()) expect(button).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Draft the protocol" }));
    await screen.findByTestId("running"); // its own
    for (const button of both()) expect(button).toBeDisabled();
    unmount();
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />); // reloaded: the status names it
    await screen.findByText(/The agent is still writing the draft\./);
    await screen.findByRole("button", { name: "Remove notes.md" });
    for (const button of both()) expect(button).toBeDisabled();
    running = null;
    await waitFor(() => both().forEach((button) => expect(button).toBeEnabled()), { timeout: 3000 });
  });

  it("takes a refusal for a running job off the screen when that job ends (#953)", async () => {
    checkpoint = "scoping";
    attachments = [{ name: "notes.md", chars: 42 }];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (init?.method === "DELETE") {
        running = { job_id: "job-0007", name: "run scoping", stage: "scoping" }; // began just before
        return new Response(JSON.stringify({ detail: "The agent's run is still in progress." }), { status: 409 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove notes.md" }));
    expect(await screen.findByText(/The agent is still writing the draft\./)).toBeInTheDocument(); // read again
    expect(screen.getByRole("alert")).toHaveTextContent("still in progress");
    running = null;
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument(), { timeout: 3000 });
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
    // with a draft to check the panel names the agent, and says at its foot where the decision is
    expect(screen.getByRole("heading", { name: "Scoping agent" })).toBeInTheDocument();
    expect(screen.getByText("Revises the draft when you ask")).toBeInTheDocument();
    expect(screen.getByText("The draft is ready. Approve it or send it back on the left.")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Chat" })).not.toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Project chat" })).toHaveClass("checking");
    expect(screen.getByRole("button", { name: "Explore" })).toBeInTheDocument(); // still offered
    vi.useRealTimers();
  });

  it("folds the finished interview under one line once scoping is approved, the later messages after it (#907)", async () => {
    checkpoint = "gather";
    history = [
      { ...message("user", "What does the budget cover?"), stage: "project" },
      message("user", "LLMs on long documents"),
      { ...message("agent", "Which years should the review cover?"), why: "The years bound what is searched.", example: "2020 to date." },
      { ...message("agent", "The library has 3 papers."), stage: "gather" },
    ];
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    const fold = (await screen.findByText("The scoping interview")).closest("details")!;
    expect(fold).not.toHaveAttribute("open"); // folded: the interview's turns are not in view
    expect(fold).toHaveTextContent("(2 messages)");
    expect(screen.getByText("Which years should the review cover?")).not.toBeVisible();
    // the stage's own messages come after it, in view
    const later = screen.getByText("The library has 3 papers.");
    expect(later).toBeVisible();
    expect(fold.compareDocumentPosition(later) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // what was said on the Project page, before the interview, stays above the fold
    const before = screen.getByText("What does the budget cover?");
    expect(fold.compareDocumentPosition(before) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    // opened on request, the interview reads as it was, without a pending question's footer
    await userEvent.click(screen.getByText("The scoping interview"));
    expect(fold).toHaveAttribute("open");
    expect(screen.getByText("Which years should the review cover?")).toBeVisible();
    expect(screen.queryByText(/Why I ask/)).not.toBeInTheDocument();
  });

  it("keeps the interview open while scoping is not yet approved", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    history = [{ ...message("agent", "Which years should the review cover?"), why: "The years bound what is searched." }];
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="scoping" />);
    expect(await screen.findByText(/Why I ask/)).toBeInTheDocument(); // the interview is still open
    expect(screen.queryByText("The scoping interview")).not.toBeInTheDocument();
  });

  it("tells the person what to ask on a stage past scoping (H14-4)", async () => {
    checkpoint = "gather";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByText("Ask about the review, its papers or what to do next.")).toBeInTheDocument();
  });

  it.each(["project", "scoping", "gather", "filter", "review", "synthesis"])(
    "is a panel beside the page on the %s stage, not a window over it (H14-1c2)",
    async (at) => {
      checkpoint = at;
      stub(() => [200, {}]);
      render(<ChatPanel slug="demo" />);
      // Filter and Review start with it hidden (the owner's choice): opened, it is the same panel
      if (at === "filter" || at === "review") await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
      expect(await screen.findByRole("complementary", { name: "Project chat" })).toHaveClass("docked");
      expect(screen.queryByRole("button", { name: /Open chat/ })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Hide chat" })).toBeInTheDocument();
      if (at !== "filter" && at !== "review") expect(screen.getByRole("textbox", { name: "Message" })).not.toHaveFocus(); // loading does not move focus
    },
  );

  it.each([
    ["the review has moved past scoping", "filter"],
    ["the review has not reached scoping", "project"],
  ])("shows the attached documents on the Scoping page when %s", async (_why, at) => {
    checkpoint = at;
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="scoping" />);
    const panel = await screen.findByRole("complementary", { name: "Project chat" });
    expect(await within(panel).findByRole("button", { name: "Attach documents" })).toBeInTheDocument();
  });

  it("shows the attached documents at an early /done address while scoping is current, as the page shows Scoping", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="done" />);
    const panel = await screen.findByRole("complementary", { name: "Project chat" });
    expect(await within(panel).findByRole("button", { name: "Attach documents" })).toBeInTheDocument();
  });

  it("keeps the attached documents off other pages, even while scoping is current", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    const panel = await screen.findByRole("complementary", { name: "Project chat" });
    expect(within(panel).getByRole("textbox", { name: "Message" })).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Attach documents" })).not.toBeInTheDocument();
    // Explore and Draft the protocol follow the stage the review is at, not the page (as before)
    expect(within(panel).getByRole("button", { name: "Explore" })).toBeInTheDocument();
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

  it("holds Explore and Draft the protocol during scoping, saying why, without a model connection (#995)", async () => {
    checkpoint = "scoping";
    stub(() => [500, { detail: "nothing should be sent" }]);
    const runs: string[] = [];
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      // opening the interview posts its fixed opening messages and calls no model
      if (init?.method === "POST" && !String(url).endsWith("/scoping/open")) runs.push(String(url));
      return base(url as string, init);
    });
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <ChatPanel slug="demo" />
      </RunHeld.Provider>,
    );
    await userEvent.type(await screen.findByLabelText("Message"), "chatbots and students");
    expect(screen.getByText(OWN_MODEL_NEEDED)).toBeInTheDocument();
    for (const name of ["Explore", "Draft the protocol"]) expect(screen.getByRole("button", { name })).toBeDisabled();
    expect(runs).toEqual([]);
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

  it("offers example requests that fill the message without sending it", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    const examples = await screen.findAllByRole("button", { name: /review|LLMs|nurses|misinformation/i });
    await userEvent.click(examples[0]);
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).not.toBe("");
    expect(posted).toEqual([]);
  });

  it("takes scoping messages on another page while scoping is current", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" />);
    await openChat();
    expect(screen.getByPlaceholderText("Say what this review should cover, or answer the agent")).toBeInTheDocument();
  });

  it("opens at the latest message when the review's stage is known only after the messages (#858)", async () => {
    history = [message("agent", "First."), message("user", "Second."), message("agent", "Latest.")];
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let release: () => void = () => {};
    const later = new Promise<void>((done) => (release = done));
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/projects/demo") && (init?.method ?? "GET") === "GET") await later; // the stage comes last
      return base(url as string, init);
    });
    const tall = vi.spyOn(HTMLOListElement.prototype, "scrollHeight", "get").mockReturnValue(900);
    render(<ChatPanel slug="demo" viewing="gather" />);
    // the history is read and in state before the stage's answer comes: the case the fix is for
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([u]) => String(u).includes("/chat"))).toBe(true));
    await act(async () => {});
    expect(screen.queryByText("Latest.")).not.toBeInTheDocument(); // no list drawn yet
    release();
    const list = await screen.findByText("Latest.");
    expect(list.closest("ol.messages")!.scrollTop).toBe(900); // the panel's list, not the folded interview inside it
    tall.mockRestore();
  });

  it("hides to the Chat button, counts new messages there, and comes back with the cursor in the box", async () => {
    history = [message("agent", "Hi.")];
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide chat" }));
    expect(screen.getByRole("button", { name: "Open chat" })).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Project chat" })).not.toBeInTheDocument();
    history = [...history, message("agent", "A new reply.")];
    act(() => FakeEventSource.emit("agent.run"));
    await userEvent.click(await screen.findByRole("button", { name: "Open chat, 1 new" }));
    expect(screen.getByRole("complementary", { name: "Project chat" })).toHaveClass("docked");
    expect(screen.getByText("Hi.")).toBeInTheDocument();
    expect(screen.getByText("A new reply.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus();
    // it is part of the page, not a dialog: Escape does not hide it
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
  });

  it("remembers the choice to hide it across stages, reviews and reloads", async () => {
    stub(() => [200, {}]);
    const first = render(<ChatPanel slug="demo" />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide chat" }));
    expect(localStorage.getItem("literate.chat.hidden")).toBe("1");
    first.unmount();
    checkpoint = "scoping";
    const second = render(<ChatPanel slug="other" viewing="scoping" />);
    await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
    expect(localStorage.getItem("literate.chat.hidden")).toBe("0");
    second.unmount();
    render(<ChatPanel slug="demo" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
  });

  it("starts hidden in a narrow window when no choice was made, and shown when the person chose so", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(max-width: 880px)" }));
    stub(() => [200, {}]);
    const narrow = render(<ChatPanel slug="demo" />);
    expect(await screen.findByRole("button", { name: "Open chat" })).toBeInTheDocument();
    narrow.unmount();
    localStorage.setItem("literate.chat.hidden", "0");
    render(<ChatPanel slug="demo" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
  });

  it("starts hidden on Filter and Review, open elsewhere, and keeps each choice apart", async () => {
    stub(() => [200, {}]);
    for (const stage of ["filter", "review"]) {
      const cramped = render(<ChatPanel slug="demo" viewing={stage} />);
      expect(await screen.findByRole("button", { name: "Open chat" })).toBeInTheDocument();
      expect(screen.queryByRole("complementary", { name: "Project chat" })).not.toBeInTheDocument();
      cramped.unmount();
    }
    const gather = render(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
    gather.unmount();
    // one click opens it on Filter, and it stays open there and on Review next time
    const filter = render(<ChatPanel slug="demo" viewing="filter" />);
    await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
    expect(screen.getByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
    expect(localStorage.getItem("literate.chat.hidden.cramped")).toBe("0");
    filter.unmount();
    const review = render(<ChatPanel slug="demo" viewing="review" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
    // hiding it there does not hide it on the other stages
    await userEvent.click(screen.getByRole("button", { name: "Hide chat" }));
    review.unmount();
    expect(localStorage.getItem("literate.chat.hidden")).toBeNull();
    render(<ChatPanel slug="demo" viewing="synthesis" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
  });

  it("counts nothing as new that was read on another stage, and moves no focus on a stage change (#845)", async () => {
    stub(() => [200, {}]);
    const { rerender } = render(<ChatPanel slug="demo" viewing="filter" />);
    // opened with the button on Filter: the cursor goes to the box; hidden again
    await userEvent.click(await screen.findByRole("button", { name: "Open chat" }));
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Hide chat" }));
    // moving to Gather shows the panel without taking the focus
    const rail = document.createElement("button");
    document.body.append(rail);
    rail.focus();
    rerender(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByRole("textbox", { name: "Message" })).not.toHaveFocus();
    expect(rail).toHaveFocus();
    rail.remove();
    // a reply comes while the panel is hidden on Filter: 1 new; it is read on Gather, where the
    // panel is open; back on Filter, nothing is counted as new
    rerender(<ChatPanel slug="demo" viewing="filter" />);
    history = [...history, message("agent", "A new reply.")];
    act(() => FakeEventSource.emit("agent.run"));
    expect(await screen.findByRole("button", { name: "Open chat, 1 new" })).toBeInTheDocument();
    rerender(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByText("A new reply.")).toBeInTheDocument();
    rerender(<ChatPanel slug="demo" viewing="filter" />);
    expect(await screen.findByRole("button", { name: "Open chat" })).toBeInTheDocument();
  });

  it("goes from open to hidden as the person moves from Gather to Filter, and back", async () => {
    stub(() => [200, {}]);
    const { rerender } = render(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
    rerender(<ChatPanel slug="demo" viewing="filter" />);
    expect(await screen.findByRole("button", { name: "Open chat" })).toBeInTheDocument();
    rerender(<ChatPanel slug="demo" viewing="gather" />);
    expect(await screen.findByRole("complementary", { name: "Project chat" })).toBeInTheDocument();
  });

  it("shows the panel when the browser's storage cannot be read or written", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    await userEvent.click(await screen.findByRole("button", { name: "Hide chat" }));
    expect(screen.getByRole("button", { name: "Open chat" })).toBeInTheDocument(); // hidden for this page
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

  it("shows the message at once, then a turning ring with the agent's steps until the reply (#1068)", async () => {
    stub(() => [200, { ok: true, reply: "Here it is.", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) await held;
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "How many papers?{Enter}");
    expect(await screen.findByText("How many papers?")).toBeInTheDocument(); // before the reply
    expect(screen.getByLabelText("Message")).toHaveValue("");
    const working = await screen.findByTestId("running");
    expect(working.querySelector(".chat-spinner")).not.toBeNull();
    act(() => FakeEventSource.emit("tool.call", JSON.stringify({ kind: "tool.call", data: { tool: "list_papers", ok: true } })));
    expect(await screen.findByText("Looked through the papers")).toBeInTheDocument();
    // a refused call (a paper kept from the agent) is not a step it took (R1-2)
    act(() => FakeEventSource.emit("tool.call", JSON.stringify({ kind: "tool.call", data: { tool: "read_paper_pages", ok: false } })));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("Read pages of a paper")).toBeNull();
    release();
    await waitFor(() => expect(screen.queryByTestId("running")).toBeNull());
  });

  it("gives the text back and drops the unsent message when the chat agent refuses (#1068 R1-4)", async () => {
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) {
        return new Response(JSON.stringify({ detail: "a run is under way" }), { status: 409 }); // nothing recorded
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "Count the papers{Enter}");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("Count the papers");
    await waitFor(() => expect(screen.queryByText("Count the papers", { selector: ".message *" })).toBeNull());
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

  it("offers a read-only member nothing to attach with, and others only beside the Scoping page", async () => {
    checkpoint = "scoping";
    stub(() => [200, {}]);
    const { unmount } = render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" viewing="scoping" person="rita" />
      </CanWrite.Provider>,
    );
    expect(await screen.findByText(/you can read the chat but not write in it/)).toBeInTheDocument();
    // the project's status has loaded (the hidden box's words depend on it): only then is the
    // absence of the button worth anything
    await screen.findByPlaceholderText("Say what this review should cover, or answer the agent");
    expect(screen.queryByRole("button", { name: "Attach documents" })).not.toBeInTheDocument();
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
    expect(screen.getByRole("button", { name: "Send" })).toHaveClass("secondary");
  });

  it("sends a message typed right after Start scoping to the interview, not the chat agent (#468)", async () => {
    checkpoint = "project"; // the panel reads the review before scoping starts
    const talked: unknown[] = [];
    stub(() => [200, { ok: true, reply: "the chat agent", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url);
      if (path.endsWith("/scoping/understanding")) return new Response(JSON.stringify({ understanding: [], ready: false }), { status: 200 });
      if (path.endsWith("/scoping/talk")) {
        talked.push(JSON.parse(String(init?.body)));
        return new Response(
          JSON.stringify({ ok: true, reply: "What years?", understanding: [], ready: false, stop_reason: "completed", reason: null, cost_usd: 0 }),
          { status: 200 },
        );
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await screen.findByText("Ask about the review, its papers or what to do next.");
    checkpoint = "scoping"; // Start scoping was pressed; no event has reached the panel yet
    stageStatus = "not_started";
    await userEvent.type(screen.getByLabelText("Message"), "Chatbots and wellbeing");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(talked).toEqual([{ text: "Chatbots and wellbeing" }]));
    expect(posted).toEqual([]); // the general chat was not used
  });

  it("gives the text back and says why when that read of the review fails (#468)", async () => {
    checkpoint = "project";
    stub(() => [200, { ok: true, reply: "the chat agent", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }]);
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await screen.findByText("Ask about the review, its papers or what to do next.");
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      url === "/api/projects/demo" ? new Response(JSON.stringify({ detail: "the server is busy" }), { status: 503 }) : base(url, init),
    );
    await userEvent.type(screen.getByLabelText("Message"), "Chatbots and wellbeing");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText(/the server is busy/)).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("Chatbots and wellbeing");
    expect(posted).toEqual([]); // not sent to the chat agent on the old place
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
    // a read-only member reads the chat and is offered no way to ask for changes
    const { unmount } = render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" viewing="scoping" person="rita" />
      </CanWrite.Provider>,
    );
    expect(await screen.findByText(/you can read the chat but not write in it/)).toBeInTheDocument();
    await screen.findByPlaceholderText("What should change in the draft?"); // the status has loaded
    expect(screen.queryByRole("button", { name: "Ask for changes" })).not.toBeInTheDocument();
    unmount();
    render(<ChatPanel slug="demo" viewing="scoping" person="dana" />);
    expect(await screen.findByPlaceholderText("What should change in the draft?")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Draft the protocol" })).not.toBeInTheDocument();
    // the Ink look of a draft to check (#836): the foot says where the decision is, and Attach stays
    const ready = "The draft is ready. Approve it or send it back on the left.";
    expect(await screen.findByText(ready)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Attach documents" })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "Add 2019");
    await userEvent.click(screen.getByRole("button", { name: "Ask for changes" }));
    expect(await screen.findByText("Revising the draft…")).toBeInTheDocument();
    expect(screen.queryByText(ready)).not.toBeInTheDocument(); // not while the agent revises it
    expect(revised).toEqual([{ by: "dana", text: "Add 2019" }]);
  });

  it("keeps the plain Chat panel, with its hint, on another stage while the draft awaits review (#836)", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="gather" person="dana" />);
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
    expect(screen.getByText("Ask for changes and the agent revises the draft. Approve it on the left when it is right.")).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Project chat" })).not.toHaveClass("checking");
    expect(screen.queryByRole("heading", { name: "Scoping agent" })).not.toBeInTheDocument();
    expect(screen.queryByText(/The draft is ready/)).not.toBeInTheDocument();
  });

  it("tells a read-only member the draft waits for a decision, not to approve it (#836)", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    stub(() => [200, {}]);
    render(
      <CanWrite.Provider value={false}>
        <ChatPanel slug="demo" viewing="scoping" person="rita" />
      </CanWrite.Provider>,
    );
    expect(await screen.findByText("The draft is ready and waits for a decision.")).toBeInTheDocument();
    expect(screen.queryByText(/Approve it or send it back/)).not.toBeInTheDocument();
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
});

describe("overlapping reads of the chat (#890)", () => {
  beforeEach(burstsDoNotWait);
  it("shows a history that comes while a later read runs, and not one that comes after a later answer", async () => {
    stub(() => [200, {}]);
    const answer = vi.mocked(fetch).getMockImplementation()!;
    const held: (() => void)[] = [];
    const replies = [["first"], ["first", "second"], ["first", "second", "fourth"], ["first", "second", "third"]];
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (url !== "/api/projects/demo/chat" || (init?.method ?? "GET") !== "GET") return answer(url, init);
      const texts = replies[held.length];
      return new Promise<Response>((resolve) =>
        held.push(() => resolve(new Response(JSON.stringify({ messages: texts.map((t) => message("agent", t)) })))),
      );
    });
    render(<ChatPanel slug="demo" />);
    await waitFor(() => expect(held).toHaveLength(1));
    act(() => FakeEventSource.emit("agent.run")); // a second read starts while the first runs
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0]()); // the first answers while the second still runs
    expect(await screen.findByText("first")).toBeInTheDocument();
    await act(async () => held[1]());
    expect(await screen.findByText("second")).toBeInTheDocument();
    act(() => FakeEventSource.emit("agent.run"));
    await waitFor(() => expect(held).toHaveLength(3));
    act(() => FakeEventSource.emit("agent.run"));
    await waitFor(() => expect(held).toHaveLength(4));
    await act(async () => held[3]()); // the later read answers first
    expect(await screen.findByText("third")).toBeInTheDocument();
    await act(async () => held[2]()); // the earlier one comes after it: not shown
    expect(screen.queryByText("fourth")).not.toBeInTheDocument();
    expect(screen.getByText("third")).toBeInTheDocument();
  });
});

describe("overlapping reads of the review's place (#890)", () => {
  beforeEach(burstsDoNotWait);
  /** Hold the status reads; the n-th answers with the n-th of `answers` (a [checkpoint, status], or a code). */
  function holdStatus(answers: ([string, string] | number)[]) {
    stub(() => [200, {}]);
    const answer = vi.mocked(fetch).getMockImplementation()!;
    const held: (() => void)[] = [];
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (url !== "/api/projects/demo" || (init?.method ?? "GET") !== "GET") return answer(url, init);
      const given = answers[held.length];
      return new Promise<Response>((resolve) =>
        held.push(() => {
          if (typeof given === "number") resolve(new Response(JSON.stringify({ detail: "the server is busy" }), { status: given }));
          else {
            [checkpoint, stageStatus] = given;
            void answer(url, init).then(resolve);
          }
        }),
      );
    });
    return held;
  }
  const about = "Ask about the review, its papers or what to do next.";
  const changes = /^Revises the draft when/; // a scoping draft to check: the scoping agent's header

  it("shows a place that comes while a later read runs, and not one that comes after a later answer", async () => {
    const held = holdStatus([["gather", "drafting"], ["scoping", "awaiting_review"], ["gather", "drafting"], ["scoping", "awaiting_review"]]);
    render(<ChatPanel slug="demo" />);
    await waitFor(() => expect(held).toHaveLength(1));
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0]());
    expect(await screen.findByText(about)).toBeInTheDocument();
    await act(async () => held[1]());
    expect(await screen.findByText(changes)).toBeInTheDocument();
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() => expect(held).toHaveLength(3));
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() => expect(held).toHaveLength(4));
    await act(async () => held[3]()); // the later read answers first
    await act(async () => held[2]()); // the earlier one comes after it: not shown
    await act(async () => {});
    expect(screen.getByText(changes)).toBeInTheDocument();
    expect(screen.queryByText(about)).not.toBeInTheDocument();
  });

  it("shows no error for a read that failed while a later one ran and answered", async () => {
    const held = holdStatus([503, ["scoping", "awaiting_review"]]);
    render(<ChatPanel slug="demo" />);
    await waitFor(() => expect(held).toHaveLength(1));
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() => expect(held).toHaveLength(2));
    await act(async () => held[0]()); // fails while the second still runs
    await act(async () => held[1]());
    expect(await screen.findByText(changes)).toBeInTheDocument();
    expect(screen.queryByText(/the server is busy/)).not.toBeInTheDocument();
  });
});

describe("quiet live updates (H14-3c)", () => {
  it("reads the messages once for a burst of events, not once per event", async () => {
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" />);
    await openChat();
    const reads = () => vi.mocked(fetch).mock.calls.filter(([url, init]) => url === "/api/projects/demo/chat" && (init?.method ?? "GET") === "GET").length;
    await waitFor(() => expect(reads()).toBe(1));
    for (const kind of ["agent.run", "stage.submit", "agent.run"]) {
      act(() => FakeEventSource.emit(kind));
      await act(async () => {}); // each event drawn on its own: a read per event would start here
    }
    await waitFor(() => expect(reads()).toBe(2));
    await act(() => new Promise((resolve) => setTimeout(resolve, 600)));
    expect(reads()).toBe(2);
  });
});

describe("the paper on screen (H5-12)", () => {
  it("is not named while a message goes to the scoping agent, which is not told of it", async () => {
    checkpoint = "scoping";
    stageStatus = "awaiting_review";
    stub(() => [200, {}]);
    render(<ChatPanel slug="demo" viewing="scoping" paper={{ id: "p1", title: "Alpha", withheld: false }} />);
    await openChat();
    expect(screen.queryByText("About the paper on screen:")).toBeNull();
  });

  it("shows the agent's Markdown formatted, HTML as text, and the person's words as typed (#1086)", async () => {
    history = [
      message("user", "**my** words"),
      message("agent", "## Options\n\n- **Narrow**: one domain\n- *Broad*: all agents\n\n<script>alert(1)</script>"),
    ];
    stub(() => [500, {}]);
    const { container } = render(<ChatPanel slug="demo" />);
    await openChat();
    const bold = await screen.findByText("Narrow");
    expect(bold.tagName).toBe("STRONG");
    expect(screen.getByRole("heading", { name: "Options" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").some((li) => li.textContent === "Broad: all agents")).toBe(true);
    expect(screen.getByText("<script>alert(1)</script>")).toBeInTheDocument();
    expect(container.querySelector(".chat-md-body script")).toBeNull();
    expect(screen.getByText("**my** words")).toBeInTheDocument(); // the person's message as typed
  });

  it("shows the reply, formatted, while it is written, then the recorded one (#1088)", async () => {
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let finish: () => void = () => {};
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) {
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode(JSON.stringify({ text: "Two **options**" }) + "\n"));
            finish = () => {
              history = [...history, message("user", "which?"), message("agent", "Two **options**: narrow or broad.")];
              controller.enqueue(encoder.encode(JSON.stringify({ text: ": narrow or broad." }) + "\n"));
              const done = { ok: true, reply: "Two **options**: narrow or broad.", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 };
              controller.enqueue(encoder.encode(JSON.stringify({ done })));
              controller.close();
            };
          },
        });
        return new Response(body, { status: 200 });
      }
      return base(url as string, init);
    });
    const { container } = render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "which?{Enter}");
    const bold = await screen.findByText("options");
    expect(bold.tagName).toBe("STRONG");
    expect(container.querySelector(".message.streaming")).not.toBeNull();
    expect(screen.queryByTestId("running")).toBeNull(); // the text replaces the ring
    act(() => finish());
    await waitFor(() => expect(container.querySelector(".message.streaming")).toBeNull());
    // the finished reply, then the recorded one, in one agent message (formatting splits its text)
    await waitFor(() => expect(container.querySelectorAll(".message.agent .chat-md-body")).toHaveLength(1));
    expect(container.querySelector(".message.agent .chat-md-body")).toHaveTextContent("Two options: narrow or broad.");
  });

  it("gives the text back when the turn is refused inside the stream (#1088)", async () => {
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) {
        return new Response(JSON.stringify({ error: "The agent's run is still in progress.", status: 409 }) + "\n", { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "Count them{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("The agent's run is still in progress.");
    expect(screen.getByLabelText("Message")).toHaveValue("Count them");
  });

  it("numbers the agent's options as written, with sub-points under their option (#1086 R2-1)", async () => {
    history = [message("agent", "1. A\n   - detail\n\n2. B\n\nThen:\n\n3. C\n4. D")];
    stub(() => [500, {}]);
    const { container } = render(<ChatPanel slug="demo" />);
    await openChat();
    await screen.findByText("B");
    const [first, second] = Array.from(container.querySelectorAll(".chat-md-body > ol"));
    const top = Array.from(first.children).map((li) => li.firstChild?.textContent);
    expect(top).toEqual(["A", "B"]); // B is the second item, so the browser numbers it 2
    expect(first.querySelector("li > ul > li")).toHaveTextContent("detail");
    expect(first.getAttribute("start")).toBeNull();
    expect(second.getAttribute("start")).toBe("3");
  });

  it("Send back with this note sends the draft back with the person's note (#1084 R1-2)", async () => {
    checkpoint = "appraisal";
    stageStatus = "awaiting_review";
    stub(() => [
      200,
      { ok: true, reply: "ok", proposed: { kind: "send_back", checkpoint: "appraisal", text: "be stricter", command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    const sent: unknown[] = [];
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/projects/demo/checkpoints/appraisal/send-back") {
        sent.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ checkpoint: "appraisal", status: "drafting" }), { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "stricter please{Enter}");
    const card = await screen.findByTestId("proposed");
    await userEvent.click(within(card).getByRole("button", { name: "Send back with this note" }));
    await waitFor(() => expect(sent).toEqual([{ by: "dana", note: "be stricter" }]));
    await waitFor(() => expect(screen.queryByTestId("proposed")).not.toBeInTheDocument());
  });

  it("puts the brief back in the box when scoping started but sending it failed (#1084 R1-1)", async () => {
    checkpoint = "project";
    stageStatus = "awaiting_review";
    const brief = "the price of obedience";
    stub(() => [
      200,
      { ok: true, reply: "ok", proposed: { kind: "start_scoping", checkpoint: "project", text: brief, command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      const u = String(url);
      if (u === "/api/projects/demo/checkpoints/project/approve") {
        checkpoint = "scoping";
        stageStatus = "not_started";
        return new Response(JSON.stringify({ checkpoint: "scoping", status: "not_started" }), { status: 200 });
      }
      if (u === "/api/projects/demo/checkpoints/scoping/talk") {
        return new Response(JSON.stringify({ detail: "another write holds the review" }), { status: 409 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" person="dana" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "reframe it{Enter}");
    const card = await screen.findByTestId("proposed");
    await userEvent.click(within(card).getByRole("button", { name: "Start scoping with this" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("another write holds the review");
    expect(screen.getByLabelText("Message")).toHaveValue(brief);
  });

  it("needs a name to act, and hides the card once the review moved on (#1084 R1-3, R1-5)", async () => {
    checkpoint = "appraisal";
    stageStatus = "awaiting_review";
    stub(() => [
      200,
      { ok: true, reply: "ok", proposed: { kind: "send_back", checkpoint: "appraisal", text: "x", command: "x" }, stop_reason: "completed", reason: null, cost_usd: 0 },
    ]);
    render(<ChatPanel slug="demo" person="" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "go{Enter}");
    const card = await screen.findByTestId("proposed");
    expect(within(card).getByRole("button", { name: "Send back with this note" })).toBeDisabled();
    checkpoint = "synthesis"; // approved on the left: the next read of the place moves on
    act(() => FakeEventSource.emit("stage.approve", JSON.stringify({ kind: "stage.approve", data: {} })));
    await waitFor(() => expect(screen.queryByTestId("proposed")).not.toBeInTheDocument());
  });

  it("a reset line replaces the text so far instead of adding to it (#1088 R1-2)", async () => {
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let finish: () => void = () => {};
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) {
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode(JSON.stringify({ text: "A wrong start" }) + "\n" + JSON.stringify({ reset: "Right" }) + "\n"));
            finish = () => {
              controller.enqueue(encoder.encode(JSON.stringify({ done: { ok: true, reply: "Right", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 } })));
              controller.close();
            };
          },
        });
        return new Response(body, { status: 200 });
      }
      return base(url as string, init);
    });
    const { container } = render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "go{Enter}");
    await waitFor(() => expect(container.querySelector(".message.streaming")).toHaveTextContent(/^LiterateRight$/));
    act(() => finish());
    await waitFor(() => expect(container.querySelector(".message.streaming")).toBeNull());
  });

  it("does not give the text back when the connection drops after the reply began (#1088 R1-7)", async () => {
    stub(() => [200, {}]);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST" && String(url).endsWith("/chat/stream")) {
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode(JSON.stringify({ text: "Half a re" }) + "\n"));
            setTimeout(() => controller.error(new TypeError("network error")), 10);
          },
        });
        return new Response(body, { status: 200 });
      }
      return base(url as string, init);
    });
    render(<ChatPanel slug="demo" />);
    await openChat();
    await userEvent.type(screen.getByLabelText("Message"), "Count them{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("The connection dropped while the reply was coming.");
    expect(screen.getByLabelText("Message")).toHaveValue(""); // not sent twice
  });
});

