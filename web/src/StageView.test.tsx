import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import StageView from "./StageView";
import type { ProjectStatus } from "./api";
import { FakeEventSource } from "./setupTests";

const PROTOCOL = "review_question: Why\nquestions:\n- id: Q1\n  text: How\n";

function status(overrides: Partial<ProjectStatus> = {}): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "scoping",
    settings_bundle: "scoping",
    protocol_version: 0,
    checkpoint: "scoping",
    status: "awaiting_review",
    done: false,
    papers: 0,
    decisions: 0,
    answers: 0,
    spent_usd: 0.0123,
    send_back_notes: [],
    ...overrides,
  };
}

type Handler = (method: string, path: string, body: unknown) => [number, unknown];

let calls: { method: string; path: string; body: unknown }[] = [];

function mockApi(handler: Handler) {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body });
      const [code, data] = handler(method, path, body);
      return new Response(JSON.stringify(data), { status: code });
    }),
  );
}

function scopingAwaitingReview(current: { status: ProjectStatus }): Handler {
  return (method, path) => {
    if (method === "GET" && path === "/projects/demo") return [200, current.status];
    if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
      return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
    }
    return [404, { detail: `unexpected ${method} ${path}` }];
  };
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("StageView", () => {
  it("shows where the project is and the latest protocol", async () => {
    const current = { status: status({ send_back_notes: ["add a cost question"] }) };
    mockApi(scopingAwaitingReview(current));
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByTestId("position")).toHaveTextContent("scoping · awaiting review");
    expect(screen.getByText("Protocol v1")).toBeInTheDocument();
    expect(screen.getByTestId("draft")).toHaveTextContent("review_question: Why");
    expect(screen.getByText("add a cost question")).toBeInTheDocument();
  });

  it("shows the project settings at the project checkpoint", async () => {
    mockApi((_method, path) => {
      if (path === "/projects/demo") return [200, status({ checkpoint: "project" })];
      return [
        200,
        {
          slug: "demo",
          checkpoint: "project",
          name: "Demo review",
          review_type: "scoping",
          settings: { reviewers: 1, required_fields: ["title", "year"] },
        },
      ];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("Project settings")).toBeInTheDocument();
    expect(screen.getByText("title, year")).toBeInTheDocument();
  });

  it("approves with the person's id", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (method === "POST" && path === "/projects/demo/checkpoints/scoping/approve") {
        current.status = status({ checkpoint: "gather.upload", status: "not_started", protocol_version: 1 });
        return [200, { approved: "scoping", checkpoint: "gather.upload", status: "not_started", done: false, brief_version: 3 }];
      }
      if (path === "/projects/demo/checkpoints/gather.upload") {
        return [200, { slug: "demo", checkpoint: "gather.upload", note: "x", document: "brief", version: 3, text: "brief" }];
      }
      return base(method, path, body);
    });
    render(<StageView slug="demo" person=" dana " />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve scoping" }));
    await waitFor(() =>
      expect(screen.getByTestId("position")).toHaveTextContent("gather.upload · not started"),
    );
    const approve = calls.find((c) => c.path.endsWith("/approve"));
    expect(approve?.body).toEqual({ by: "dana" });
  });

  it("offers no decision without a person's id and none outside review", async () => {
    const current = { status: status() };
    mockApi(scopingAwaitingReview(current));
    const { unmount } = render(<StageView slug="demo" person="  " />);
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeDisabled();
    expect(screen.getByText(/Enter your name/)).toBeInTheDocument();
    unmount();
    current.status = status({ status: "drafting" });
    render(<StageView slug="demo" person="dana" />);
    await screen.findByTestId("position");
    expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send back" })).not.toBeInTheDocument();
  });

  it("sends back with a note and shows the API's refusal", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (path.endsWith("/send-back")) return [409, { detail: "send_back needs a human id, got 'agent'" }];
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="agent" />);
    const send = await screen.findByRole("button", { name: "Send back" });
    expect(send).toBeDisabled(); // no note yet
    await userEvent.type(screen.getByLabelText("Note for the agent"), "add cost");
    await userEvent.click(send);
    expect(await screen.findByRole("alert")).toHaveTextContent("send_back needs a human id");
    expect(calls.find((c) => c.path.endsWith("/send-back"))?.body).toEqual({
      by: "agent",
      note: "add cost",
    });
  });

  it("edits the protocol and keeps the text when it is invalid", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    let attempts = 0;
    mockApi((method, path, body) => {
      if (method === "PUT") {
        attempts += 1;
        return attempts === 1
          ? [422, { detail: "invalid protocol: questions must not be empty" }]
          : [200, { edited: "scoping", protocol_version: 2, status: "awaiting_review" }];
      }
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    const area = screen.getByLabelText("Protocol YAML");
    expect(area).toHaveValue(PROTOCOL);
    await userEvent.clear(area);
    await userEvent.type(area, "review_question: x");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid protocol");
    expect(screen.getByLabelText("Protocol YAML")).toHaveValue("review_question: x");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    await waitFor(() => expect(screen.queryByLabelText("Protocol YAML")).not.toBeInTheDocument());
    const put = calls.filter((c) => c.method === "PUT").at(-1);
    expect(put?.body).toEqual({ by: "dana", text: "review_question: x" });
  });

  it("shows an error when the project cannot be loaded", async () => {
    mockApi(() => [404, { detail: "no project 'demo'" }]);
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("no project 'demo'")).toBeInTheDocument();
  });

  it("runs the scoping agent and waits for its job", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const current = { status: status({ status: "not_started" }) };
    let polls = 0;
    mockApi((method, path, body) => {
      if (method === "POST" && path.endsWith("/scoping/run")) {
        current.status = status({ status: "drafting" });
        return [202, { job_id: "job-0001" }];
      }
      if (path.endsWith("/jobs/job-0001")) {
        polls += 1;
        if (polls < 2) return [200, { job_id: "job-0001", state: "running" }];
        current.status = status({ status: "awaiting_review" });
        return [200, { job_id: "job-0001", state: "done", result: { ok: true, stop_reason: "completed", protocol_version: 1, reason: null, cost_usd: 0 } }];
      }
      return scopingAwaitingReview(current)(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Request for the agent"), "be brief");
    await userEvent.click(screen.getByRole("button", { name: "Run scoping agent" }));
    expect(await screen.findByTestId("running")).toBeInTheDocument();
    expect(calls.find((c) => c.path.endsWith("/scoping/run"))?.body).toEqual({ request: "be brief" });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    await waitFor(() => expect(screen.queryByTestId("running")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("shows a failed run's reason", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const current = { status: status({ status: "not_started" }) };
    mockApi((method, path, body) => {
      if (method === "POST" && path.endsWith("/scoping/run")) return [202, { job_id: "job-0001" }];
      if (path.endsWith("/jobs/job-0001")) {
        current.status = status({ status: "failed" });
        return [200, { job_id: "job-0001", state: "done", result: { ok: false, stop_reason: "error", protocol_version: null, reason: "error: HTTP 500", cost_usd: 0 } }];
      }
      return scopingAwaitingReview(current)(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run scoping agent" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("The scoping agent failed: error: HTTP 500");
    expect(screen.getByRole("button", { name: "Run scoping agent" })).toBeInTheDocument(); // can retry
    vi.useRealTimers();
  });

  it("offers no run while awaiting review or at a checkpoint without an agent", async () => {
    const current = { status: status() };
    mockApi(scopingAwaitingReview(current));
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    await screen.findByTestId("position");
    expect(screen.queryByRole("button", { name: /Run .* agent/ })).not.toBeInTheDocument();
    unmount();
    mockApi((_method, path) =>
      path === "/projects/demo"
        ? [200, status({ checkpoint: "gather.upload", status: "not_started" })]
        : [200, { slug: "demo", checkpoint: "gather.upload", note: "x", document: "brief", version: 2, text: "b" }],
    );
    render(<StageView slug="demo" person="dana" />);
    await screen.findByTestId("position");
    expect(screen.queryByRole("button", { name: /Run .* agent/ })).not.toBeInTheDocument();
  });

  it("reloads when the project records a new event", async () => {
    const current = { status: status({ status: "drafting" }) };
    mockApi(scopingAwaitingReview(current));
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByTestId("position")).toHaveTextContent("scoping · drafting");
    current.status = status();
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() =>
      expect(screen.getByTestId("position")).toHaveTextContent("scoping · awaiting review"),
    );
    unmount();
    expect(FakeEventSource.instances.every((s) => s.closed)).toBe(true);
  });

  it("shows the API's message when an approval is refused", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) =>
      path.endsWith("/approve")
        ? [409, { detail: "approve needs a human id, got 'agent'" }]
        : base(method, path, body),
    );
    render(<StageView slug="demo" person="agent" />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve scoping" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("approve needs a human id");
  });

  it("closes the editor when the draft leaves review", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (path.endsWith("/send-back")) {
        current.status = status({ status: "sent_back" });
        return [200, { status: "sent_back" }];
      }
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    expect(screen.getByLabelText("Protocol YAML")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Note for the agent"), "add cost");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    await waitFor(() => expect(screen.queryByLabelText("Protocol YAML")).not.toBeInTheDocument());
  });

  it("never starts a poll while the previous one is still waiting", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const current = { status: status({ status: "not_started" }) };
    let release: (() => void) | null = null;
    let jobRequests = 0;
    mockApi(scopingAwaitingReview(current));
    const plain = globalThis.fetch;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST" && url.endsWith("/scoping/run")) {
          return new Response(JSON.stringify({ job_id: "job-0001" }), { status: 202 });
        }
        if (url.endsWith("/jobs/job-0001")) {
          jobRequests += 1;
          await new Promise<void>((resolve) => {
            release = resolve;
          });
          return new Response(JSON.stringify({ job_id: "job-0001", state: "running" }), { status: 200 });
        }
        return plain(url, init);
      }),
    );
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run scoping agent" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5500); // five poll intervals while the first answer hangs
    });
    expect(jobRequests).toBe(1);
    await act(async () => {
      release?.();
      await vi.advanceTimersByTimeAsync(1500); // answered: the next poll is scheduled
    });
    expect(jobRequests).toBe(2);
    vi.useRealTimers();
  });

  it("keeps tracking a run through a failed poll", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const current = { status: status({ status: "not_started" }) };
    let polls = 0;
    mockApi((method, path, body) => {
      if (method === "POST" && path.endsWith("/scoping/run")) return [202, { job_id: "job-0001" }];
      if (path.endsWith("/jobs/job-0001")) {
        polls += 1;
        if (polls === 1) return [502, { detail: "proxy blip" }];
        if (polls === 2) return [200, { job_id: "job-0001", state: "running" }];
        current.status = status();
        return [200, { job_id: "job-0001", state: "done", result: { ok: true, stop_reason: "completed", protocol_version: 1, reason: null, cost_usd: 0 } }];
      }
      return scopingAwaitingReview(current)(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Run scoping agent" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(screen.getByTestId("running")).toBeInTheDocument(); // still tracking after the blip
    expect(screen.queryByRole("button", { name: "Run scoping agent" })).not.toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    vi.useRealTimers();
  });

  it("clears a load error when a later load works, but keeps a run's failure", async () => {
    let fail = true;
    const current = { status: status({ status: "not_started" }) };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (fail && path === "/projects/demo") return [500, { detail: "disk error" }];
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("disk error")).toBeInTheDocument();
    fail = false;
    act(() => FakeEventSource.emit("stage.submit"));
    expect(await screen.findByTestId("position")).toBeInTheDocument();
    expect(screen.queryByText("disk error")).not.toBeInTheDocument();
  });

  it("labels a later document and shows a view's facts when there is none", async () => {
    mockApi((method, path) => {
      if (path === "/projects/demo") return [200, status({ checkpoint: "synthesis" })];
      if (path === "/projects/demo/checkpoints/synthesis") {
        return [200, { slug: "demo", checkpoint: "synthesis", document: "report", version: 2, text: "# Report" }];
      }
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("Report v2")).toBeInTheDocument();
  });

  it("shows the facts of a view without a document", async () => {
    mockApi((method, path) => {
      if (path === "/projects/demo") return [200, status({ checkpoint: "filter" })];
      if (path === "/projects/demo/checkpoints/filter") {
        return [200, { slug: "demo", checkpoint: "filter", checks_due: ["p-1"], final: { include: 1 } }];
      }
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByTestId("facts")).toHaveTextContent('"checks_due"');
    expect(screen.queryByText("Nothing drafted yet.")).not.toBeInTheDocument();
  });
});
