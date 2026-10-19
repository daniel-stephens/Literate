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
let posted: unknown[] = [];

function stub(reply: (text: string) => [number, unknown]) {
  posted = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if ((init?.method ?? "GET") === "POST") {
        const body = JSON.parse(String(init?.body));
        posted.push(body);
        const [code, data] = reply(body.text);
        history = [...history, message("user", body.text)];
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
});

describe("ChatPanel", () => {
  it("shows the chat, sends a message and shows the reply", async () => {
    history = [message("user", "hello"), message("agent", "Hi.")];
    stub(() => {
      history = [...history, message("agent", "Scoping is next.")];
      return [200, { ok: true, reply: "Scoping is next.", proposed: null, stop_reason: "completed", reason: null, cost_usd: 0 }];
    });
    render(<ChatPanel slug="demo" />);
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
    await screen.findByRole("button", { name: "Send" });
    history = [message("agent", "Recorded while the page was loading.")];
    act(() => FakeEventSource.open());
    expect(await screen.findByText("Recorded while the page was loading.")).toBeInTheDocument();
  });
});
