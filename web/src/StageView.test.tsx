import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import StageView from "./StageView";
import { spentLabel } from "./stages";
import type { ProjectStatus } from "./api";
import * as reads from "./data/reads";
import { FakeEventSource } from "./setupTests";
import { OWN_MODEL_NEEDED } from "./access";
import { announceConfig } from "./reviewConfig";
import { stageTitle } from "./stages";

const PROTOCOL = "review_question: Why\nquestions:\n- id: Q1\n  text: How\n";
/** The same protocol as the view's structured `protocol` fact (H1-12b). */
const STRUCTURED = {
  review_question: "Why",
  research_questions: [],
  questions: [
    { id: "Q1", text: "How", answer_type: "text", categories: [], kind: "extract", serves: [], source: "agent", duplicate_of: null },
  ],
  inclusion: [],
  exclusion: [],
  recommendation: null,
  clarifying_questions: [],
  suggestions: [],
};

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

/** Bursts of events do not wait for the reads under way, as once their wait is at its limit
 * (BURST_HOLD_MS): the way two reads still come to overlap by events alone (#986). */
function burstsDoNotWait() {
  const spy = vi.spyOn(reads, "reading").mockReturnValue(false);
  return () => spy.mockRestore(); // Vitest calls it after the test
}

describe("StageView", () => {
  it("shows where the project is and the latest protocol", async () => {
    const current = { status: status({ send_back_notes: ["add a cost question"] }) };
    mockApi(scopingAwaitingReview(current));
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByTestId("position")).toHaveTextContent("Scoping · waiting for you");
    expect(screen.getByText("Protocol v1")).toBeInTheDocument();
    expect(screen.getByText("Why")).toBeInTheDocument();
    expect(screen.getByText("How")).toBeInTheDocument();
    expect(screen.getByTestId("draft")).toHaveTextContent("review_question: Why");
    expect(screen.getByText("add a cost question")).toBeInTheDocument();
  });

  it("links the protocol version to the protocol page once a protocol is adopted (H13-7b)", async () => {
    const current = { status: status({ protocol_version: 0 }) };
    mockApi(scopingAwaitingReview(current));
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    const facts = await screen.findByRole("group", { name: "About this review" });
    expect(within(facts).getByText("protocol v0")).toBeInTheDocument();
    expect(within(facts).queryByRole("link", { name: "protocol v0" })).not.toBeInTheDocument(); // none yet
    unmount();
    current.status = status({ protocol_version: 2 });
    render(<StageView slug="demo" person="dana" />);
    const link = await screen.findByRole("link", { name: "protocol v2" });
    expect(link).toHaveAttribute("href", "/reviews/demo/protocol");
  });

  it("warns when the model behind a name changed, and says nothing when it did not (H13-12)", async () => {
    const change = {
      runtime: "openai",
      name: "gpt-4o-mini",
      before: "gpt-4o-mini-2024-07-18",
      after: "gpt-4o-mini-2026-01-01",
      time: "2026-12-03T09:00:00Z",
      stage: "filter",
      calls_before: 412,
      message:
        "The model behind `gpt-4o-mini` (openai) changed from `gpt-4o-mini-2024-07-18` to `gpt-4o-mini-2026-01-01` on 2026-12-03, during filter, after 412 calls. Work done before and after comes from different models.",
    };
    mockApi(scopingAwaitingReview({ status: status({ model_changes: [change] }) }));
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    const warning = await screen.findByRole("region", { name: "Model change" });
    expect(within(warning).getByRole("heading", { name: "The model changed during this review" })).toBeInTheDocument();
    expect(within(warning).getByRole("listitem")).toHaveTextContent(
      "The model behind gpt-4o-mini (openai) changed from gpt-4o-mini-2024-07-18 to gpt-4o-mini-2026-01-01 on 2026-12-03, during filter, after 412 calls.",
    );
    expect(within(warning).getByText("The Methods download (methods.md) records it.")).toBeInTheDocument();
    unmount();
    // many flips (a provider moving a name step by step): the latest three, and a count
    const flips = Array.from({ length: 7 }, (_, i) => ({ ...change, message: `Change ${i + 1}.` }));
    mockApi(scopingAwaitingReview({ status: status({ model_changes: flips }) }));
    const many = render(<StageView slug="demo" person="dana" />);
    const long = await screen.findByRole("region", { name: "Model change" });
    expect(within(long).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Change 5.", "Change 6.", "Change 7."]);
    expect(within(long).getByText("These are the latest of 7 changes. The Methods download (methods.md) records them all.")).toBeInTheDocument();
    many.unmount();
    // no change, or a server from before H13-12: no warning
    for (const quiet of [status({ model_changes: [] }), status()]) {
      mockApi(scopingAwaitingReview({ status: quiet }));
      const page = render(<StageView slug="demo" person="dana" />);
      await screen.findByTestId("position");
      expect(screen.queryByRole("region", { name: "Model change" })).toBeNull();
      page.unmount();
    }
  });

  it("disables approve, send back and edit for a read-only member, and says why (H12-2b)", async () => {
    mockApi(scopingAwaitingReview({ status: status({ role: "read-only" }) }));
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send back" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit protocol" })).toBeDisabled();
    expect(screen.getByText(/Your role in this review is read-only/)).toBeInTheDocument();
    expect(screen.queryByText(/Enter your name/)).not.toBeInTheDocument(); // the name is not what is missing
  });

  it("says why the agent cannot run on a server without models of its own, and leaves approval open (#995)", async () => {
    const review = { runtime: null, model: null, base_url: null, databases: null, budget_usd: null, connection: null };
    mockApi((method, path) => {
      if (path === "/config") return [200, { runtimes: [], connectors: [], problems: [], budget_usd: 25, server_models: false }];
      if (path === "/projects/demo/config") return [200, review];
      return scopingAwaitingReview({ status: status({ role: "owner" }) })(method, path, undefined);
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText(OWN_MODEL_NEEDED)).toHaveAttribute("role", "status");
    expect(screen.getByRole("button", { name: "Approve scoping" })).toBeEnabled(); // calls no model
    act(() => announceConfig("demo", { ...review, connection: 4 })); // the owner chose one
    expect(screen.queryByText(OWN_MODEL_NEEDED)).not.toBeInTheDocument();
  });

  it("opens the members panel from the project page", async () => {
    mockApi((method, path) => {
      if (path === "/projects/demo/members") return [200, { members: [{ username: "dana", role: "reviewer" }], role: "reviewer" }];
      return scopingAwaitingReview({ status: status({ role: "reviewer" }) })(method, path, undefined);
    });
    render(<StageView slug="demo" person="dana" />);
    const toggle = await screen.findByRole("button", { name: "Members" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByRole("region", { name: "People on this review" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve scoping" })).toBeEnabled(); // a reviewer may approve
  });

  it("opens a finished review without asking for a checkpoint called done", async () => {
    const finished = status({ checkpoint: "done", status: "approved", done: true });
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, finished];
      // the done view shows the signed-off report and its downloads (#331)
      if (method === "GET" && path === "/projects/demo/checkpoints/synthesis") {
        return [200, { slug: "demo", checkpoint: "synthesis", document: "report", version: 1, text: "# Report", citations: [] }];
      }
      if (method === "GET" && path === "/projects/demo/reports") {
        return [200, { files: [{ name: "report.md", exists: true, modified: null, bytes: 10 }], report_version: 1 }];
      }
      if (method === "GET" && path === "/projects/demo/synthesis-plan") {
        return [200, { quality_scoring: false, outcomes: [], blocked: null, latest: null, approved: null, certainty: null }];
      }
      return [422, { detail: "unknown checkpoint" }];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("The review is complete")).toBeInTheDocument();
    // wait for every load to land before saying none of them failed
    await screen.findByRole("article", { name: "Report v1" });
    await screen.findByRole("link", { name: "report.md" }); // only there once the reports load has landed
    expect(calls.some((c) => c.path.endsWith("/checkpoints/done"))).toBe(false);
    // once the review is complete the downloads come before the report (this fixture is a scoping
    // review, which has no synthesis plan)
    const downloads = screen.getByRole("region", { name: "Downloads" });
    const report = screen.getByRole("article", { name: "Report v1" });
    expect(downloads.compareDocumentPosition(report) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getAllByRole("region", { name: "Downloads" })).toHaveLength(1);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers no Insights view and asks for no flow counts (H5-17)", async () => {
    const current = { status: status({ checkpoint: "review", status: "drafting" }) };
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, current.status];
      if (method === "GET" && path === "/projects/demo/checkpoints/review") return [200, { slug: "demo", checkpoint: "review" }];
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("button", { name: /Review/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Insights" })).toBeNull();
    expect(calls.some((c) => c.path.endsWith("/insights"))).toBe(false);
  });

  it("shows the project settings at the project checkpoint", async () => {
    const calls: [string, string, unknown][] = [];
    mockApi((method, path, body) => {
      calls.push([method, path, body]);
      if (path.endsWith("/approve")) return [200, status({ checkpoint: "scoping", status: "not_started" })];
      if (path === "/projects/demo") return [200, status({ checkpoint: "project" })];
      return [
        200,
        {
          slug: "demo",
          checkpoint: "project",
          name: "Demo review",
          review_type: "scoping",
          settings: {
            reviewers: 1,
            required_fields: ["title", "year"],
            agent_may_exclude_alone: false,
            human_checks: "spot_check:0.2",
          },
        },
      ];
    });
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("heading", { level: 1, name: "Project settings" })).toBeInTheDocument();
    expect(screen.getByText("Check the setup, then start")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Rules for a scoping review" })).toBeInTheDocument();
    expect(screen.getByText(/^Set by the review type/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Rules for a scoping review" }).closest("details")).not.toHaveAttribute(
      "open",
    );
    expect(screen.getByText("title, year")).toBeInTheDocument();
    expect(screen.getByText("One person")).toBeInTheDocument();
    expect(screen.getByText("No. A person confirms every exclusion.")).toBeInTheDocument();
    expect(screen.getByText("A 20% spot check")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start scoping" })).toBeEnabled();
    expect(screen.getByText(/Uses the LLM and budget above/)).toBeInTheDocument();
    expect(screen.queryByText(/databases/)).not.toBeInTheDocument(); // there is no databases panel (#978)
    // no agent writes the settings: nothing to send back
    expect(screen.queryByLabelText("Note for the agent")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send back" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start scoping" }));
    expect(calls).toContainEqual(["POST", "/projects/demo/checkpoints/project/approve", { by: "dana" }]);
  });

  it("shows no database panel on the Project page, whatever an older server says about searching (#978)", async () => {
    for (const search of [true, false]) {
      mockApi((_method, path) => {
        if (path === "/projects/demo") return [200, status({ checkpoint: "project", search })];
        if (path === "/config") {
          return [200, { runtimes: [], default_runtime: "openai", runtime_env: "LITERATE_RUNTIME", budget_usd: 25, budget_env: "LITERATE_BUDGET_USD", fallback_price: { input_usd: 1, output_usd: 1 }, auto_approve: false, search, search_env: "LITERATE_SEARCH", connectors: [], problems: [] }];
        }
        if (path === "/projects/demo/config") return [200, { runtime: null, model: null, databases: null }];
        return [200, { slug: "demo", checkpoint: "project", name: "Demo review", review_type: "scoping", settings: { reviewers: 1, required_fields: [], agent_may_exclude_alone: false, human_checks: "all" } }];
      });
      const { unmount } = render(<StageView slug="demo" person="dana" />);
      await screen.findByRole("heading", { level: 1, name: "Project settings" });
      await screen.findByRole("region", { name: "LLM connection" }); // the settings have drawn
      expect(screen.queryByRole("region", { name: "Databases" })).toBeNull();
      unmount();
    }
  });

  it("says Gather is upload-only when it is opened from another stage while searching is off", async () => {
    mockApi((_method, path) => {
      if (path === "/projects/demo") return [200, status({ checkpoint: "filter", status: "not_started", search: false })];
      return [200, { slug: "demo", checkpoint: "filter" }];
    });
    const user = userEvent.setup();
    render(<StageView slug="demo" person="dana" />);
    await user.click(await screen.findByRole("button", { name: "Gather" }));
    expect(await screen.findByText(/The agent drafts keywords and a Boolean query for each database you pick/)).toBeInTheDocument();
  });

  it("offers the criteria trial only while a scoping draft awaits review (H7-2b)", async () => {
    for (const [checkpoint, state, version, shown] of [
      ["scoping", "awaiting_review", 1, true],
      ["scoping", "not_started", null, false],
      ["scoping", "drafting", 1, false], // a revision is being drafted
      ["gather.upload", "awaiting_review", 1, false], // scoping approved, opened as a past stage
    ] as const) {
      mockApi((_method, path) => {
        if (path === "/projects/demo") return [200, status({ checkpoint, status: state })];
        if (path === "/projects/demo/checkpoints/scoping/criteria-trial") return [200, null];
        if (path.endsWith("/protocol/amendments")) return [200, { amendments: [] }];
        if (path === "/projects/demo/checkpoints/scoping") {
          return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version, text: version ? "review_question: Why?" : undefined }];
        }
        return [200, {}];
      });
      const { unmount } = render(<StageView slug="demo" person="dana" />);
      await screen.findByTestId("position");
      if (checkpoint !== "scoping") {
        await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
        expect(await screen.findByRole("heading", { level: 1, name: stageTitle("scoping") })).toBeInTheDocument();
      }
      if (shown) expect(await screen.findByRole("region", { name: "Try the criteria on your papers" })).toBeInTheDocument();
      else expect(screen.queryByRole("region", { name: "Try the criteria on your papers" })).toBeNull();
      unmount();
    }
  });

  it("shows the approved settings again when a finished stage is opened", async () => {
    mockApi((_method, path) => {
      if (path === "/projects/demo") return [200, status({ status: "not_started" })];
      if (path === "/projects/demo/checkpoints/project") {
        return [200, { slug: "demo", checkpoint: "project", review_type: "scoping", settings: { reviewers: 2 } }];
      }
      return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: null }];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Project" }));
    expect(screen.getByText("Settings approved")).toBeInTheDocument();
    expect(await screen.findByText("You, blind to the agent; disagreements adjudicated")).toBeInTheDocument();
  });

  it("shows what the agent understood only while no protocol is drafted", async () => {
    const understood = { understanding: [{ label: "Years", value: "2020 to date" }], ready: false };
    const current = { status: status({ status: "not_started" }), version: null as number | null };
    mockApi((_method, path) => {
      if (path === "/projects/demo") return [200, current.status];
      if (path.endsWith("/scoping/understanding")) return [200, understood];
      if (path === "/projects/demo/checkpoints/scoping") {
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: current.version, text: current.version ? PROTOCOL : null }];
      }
      return [200, { directions: [], version: null }];
    });
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("heading", { name: "What the agent understood so far" })).toBeInTheDocument();
    expect(screen.getByText("2020 to date")).toBeInTheDocument();
    unmount();
    current.status = status({ status: "awaiting_review" });
    current.version = 1;
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("Protocol v1")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "What the agent understood so far" })).not.toBeInTheDocument();
  });

  it("says what to do next and confirms an approval", async () => {
    const current = { status: status({ status: "not_started" }) };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (method === "POST" && path.endsWith("/approve")) {
        current.status = status({ checkpoint: "gather.upload", status: "not_started" });
        return [200, { approved: "scoping", checkpoint: "gather.upload", status: "not_started", done: false, brief_version: 2 }];
      }
      if (path === "/projects/demo/checkpoints/gather.upload") {
        return [200, { slug: "demo", checkpoint: "gather.upload", note: "x", document: "brief", version: 2, text: "b" }];
      }
      return base(method, path, body);
    });
    const { unmount } = render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("Talk your review through in the chat")).toBeInTheDocument();
    unmount();
    current.status = status();
    render(<StageView slug="demo" person="dana" />);
    // a draft to check: one line on what to do and where this is in scoping, not the next-step box
    const next = await screen.findByRole("region", { name: "Next step" });
    expect(next).toHaveTextContent("Read the draft, try its criteria on your papers, then approve it or send it back.");
    const trail = within(next).getByRole("list", { name: "Scoping, step by step" });
    expect(within(trail).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["✓Draft (done)", "2Check the draft", "3Approve"]);
    expect(within(trail).getByText("Check the draft").closest("li")).toHaveAttribute("aria-current", "step");
    expect(screen.queryByText("Read the protocol, then decide")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Approve scoping" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved. Gather is next.");
    expect(screen.getByRole("heading", { level: 1, name: "Gather papers" })).toBeInTheDocument();
    expect(await screen.findByLabelText("PDF files")).toBeEnabled(); // gather starts on this page, once its code has come
  });

  it("adds a suggestion to the draft awaiting review", async () => {
    const current = { status: status() };
    const text = PROTOCOL + "suggestions:\n- id: S1\n  kind: question\n  text: Is cost reported?\n  answer_type: yes_no\n";
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, current.status];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text }];
      }
      if (method === "POST" && path === "/projects/demo/checkpoints/scoping/suggestions/S1/accept") {
        return [200, { protocol_version: 2, status: "awaiting_review" }];
      }
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    // while the protocol is being edited, adding would be overwritten by the form's save
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    expect(screen.queryByRole("button", { name: "Add: Is cost reported?" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(await screen.findByRole("button", { name: "Add: Is cost reported?" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Added. Saved as protocol v2.");
    expect(calls.find((c) => c.path.endsWith("/suggestions/S1/accept"))?.body).toEqual({ by: "dana" });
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
      expect(screen.getByTestId("position")).toHaveTextContent("Gather: upload · not started"),
    );
    // the checkpoint's id and status stay in the pill's title (#900)
    expect(screen.getByTestId("position")).toHaveAttribute("title", "gather.upload · not_started");
    const approve = calls.find((c) => c.path.endsWith("/approve"));
    expect(approve?.body).toEqual({ by: "dana" });
  });

  it("offers a read-only member no decision, and no one a decision outside review", async () => {
    const current = { status: status({ role: "read-only" }) };
    mockApi(scopingAwaitingReview(current));
    const { unmount } = render(<StageView slug="demo" person="rita" />);
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeDisabled();
    expect(screen.queryByText(/Enter your name/)).not.toBeInTheDocument(); // no one is asked for a name any more (#572)
    expect(screen.getByText("Your approval is recorded with your name.")).toBeInTheDocument();
    expect(screen.getByLabelText("Note for the agent")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send back" })).toBeInTheDocument();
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

  describe("while a job runs (#953)", () => {
    const DRAFTING = { job_id: "job-0001", name: "run scoping", stage: "scoping" };
    const BUSY = "The agent's run is still in progress. Wait for it to finish, then try again.";
    /** The API with a job that ends when `job.ended` is set, as the server has it. */
    function withJob(current: { status: ProjectStatus }, job: { ended: boolean }): Handler {
      const base = scopingAwaitingReview(current);
      return (method, path, body) => {
        if (path === "/projects/demo/jobs/job-0001")
          return [200, job.ended ? { job_id: "job-0001", state: "done", result: { ok: true } } : { job_id: "job-0001", state: "running" }];
        return base(method, path, body);
      };
    }

    it("holds back every write on Scoping, says why, and gives them back when the job ends", async () => {
      const current = { status: status({ papers: 2, job: DRAFTING }) };
      const job = { ended: false };
      mockApi(withJob(current, job));
      render(<StageView slug="demo" person="dana" />);
      const approve = await screen.findByRole("button", { name: "Approve scoping" });
      const dock = screen.getByRole("group", { name: "Your decision" });
      expect(dock).toHaveTextContent("The agent is still writing the draft. You can decide once it has finished.");
      await userEvent.type(screen.getByLabelText("Note for the agent"), "add cost");
      const others = [
        screen.getByRole("button", { name: "Send back" }),
        screen.getByRole("button", { name: "Edit protocol" }),
        screen.getByRole("button", { name: "Try the criteria on 2 papers" }),
        screen.getByLabelText("PDF files"),
      ];
      for (const control of [approve, ...others]) expect(control).toBeDisabled();
      // the job ends with no event to say so: the page has followed the job itself
      job.ended = true;
      current.status = status({ papers: 2, job: null });
      await waitFor(() => expect(approve).toBeEnabled(), { timeout: 3000 });
      for (const control of others) expect(control).toBeEnabled();
      expect(dock).not.toHaveTextContent("still writing");
    });

    it("gives the buttons back when the job has ended but the status cannot be read", async () => {
      const current = { status: status({ job: DRAFTING }) };
      const job = { ended: false };
      const base = withJob(current, job);
      mockApi((method, path, body) => (job.ended && path === "/projects/demo" ? [500, { detail: "no answer" }] : base(method, path, body)));
      render(<StageView slug="demo" person="dana" />);
      const approve = await screen.findByRole("button", { name: "Approve scoping" });
      expect(approve).toBeDisabled();
      job.ended = true;
      await waitFor(() => expect(approve).toBeEnabled(), { timeout: 3000 });
      expect(await screen.findByRole("alert")).toHaveTextContent("no answer"); // the failed read is said
    });

    it("keeps why exploring failed on screen after the status is read again, until a later run", async () => {
      const exploring = { ...DRAFTING, name: "explore scoping" };
      const current = { status: status({ status: "not_started" }) };
      const base = scopingAwaitingReview(current);
      let ended = false;
      mockApi((method, path, body) => {
        if (method === "GET" && path.endsWith("/checkpoints/scoping")) return [200, { slug: "demo", checkpoint: "scoping", version: null }];
        if (path.endsWith("/checkpoints/scoping/directions")) return [200, { version: null, request: null, notes: null, directions: [] }];
        if (method === "POST" && path.endsWith("/scoping/explore")) {
          current.status = status({ status: "not_started", job: exploring });
          return [202, { job_id: "job-0001" }];
        }
        if (path === "/projects/demo/jobs/job-0001" && ended) {
          current.status = status({ status: "not_started", job: null });
          return [200, { job_id: "job-0001", state: "done", result: { ok: false, stop_reason: "invalid_output", reason: "fewer than two directions" } }];
        }
        if (path.startsWith("/projects/demo/jobs/")) return [200, { job_id: path.slice(-8), state: "running" }];
        return base(method, path, body);
      });
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("tab", { name: "Directions" }));
      const explore = await screen.findByRole("button", { name: "Explore directions" });
      await userEvent.click(explore);
      await screen.findByText(/still exploring directions/); // the page follows the job too
      ended = true;
      await waitFor(() => expect(explore).toBeEnabled(), { timeout: 4000 }); // both have seen it end
      await waitFor(() => expect(screen.queryByText(/still exploring directions/)).not.toBeInTheDocument());
      await new Promise((resolve) => setTimeout(resolve, 300)); // and the read after it is in
      expect(screen.getByRole("alert")).toHaveTextContent("Exploring directions failed: fewer than two directions");
      // a later run the page did not start (Draft the protocol, in the chat) makes it out of date
      current.status = status({ status: "drafting", job: { ...DRAFTING, job_id: "job-0002" } });
      act(() => FakeEventSource.emit("job.queued"));
      await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument(), { timeout: 3000 });
    });

    it("clears why exploring failed when the person explores again", async () => {
      let runs = 0;
      const base = scopingAwaitingReview({ status: status({ status: "not_started" }) });
      mockApi((method, path, body) => {
        if (method === "GET" && path.endsWith("/checkpoints/scoping")) return [200, { slug: "demo", checkpoint: "scoping", version: null }];
        if (path.endsWith("/checkpoints/scoping/directions")) return [200, { version: null, request: null, notes: null, directions: [] }];
        if (method === "POST" && path.endsWith("/scoping/explore")) return [202, { job_id: `job-000${(runs += 1)}` }];
        if (path === "/projects/demo/jobs/job-0001") return [200, { job_id: "job-0001", state: "failed", error: "no answer" }];
        if (path === "/projects/demo/jobs/job-0002") return [200, { job_id: "job-0002", state: "running" }];
        return base(method, path, body);
      });
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("tab", { name: "Directions" }));
      const explore = await screen.findByRole("button", { name: "Explore directions" });
      await userEvent.click(explore);
      await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Exploring directions failed: no answer"), { timeout: 3000 });
      await userEvent.click(explore);
      await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    });

    it("reads the status again when a part of the page is refused", async () => {
      const current = { status: status({ papers: 2 }) };
      const base = withJob(current, { ended: false });
      mockApi((method, path, body) => {
        if (method === "POST") {
          current.status = status({ papers: 2, job: DRAFTING });
          return [409, { detail: BUSY }];
        }
        return base(method, path, body);
      });
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("button", { name: "Try the criteria on 2 papers" }));
      expect(await screen.findByText(/still writing the draft/)).toBeInTheDocument();
      expect(screen.getByText(BUSY)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Approve scoping" })).toBeDisabled();
    });

    it("holds back writing the protocol yourself before a draft", async () => {
      const current = { status: status({ status: "not_started", job: { ...DRAFTING, name: "explore scoping" } }) };
      mockApi(withJob(current, { ended: false }));
      render(<StageView slug="demo" person="dana" />);
      expect(await screen.findByRole("button", { name: "Write the protocol yourself" })).toBeDisabled();
      expect(screen.getByText("The agent is still exploring directions. You can go on once it has finished.")).toBeInTheDocument();
    });

    it("holds back what Gather writes while the queries are drafted, and says why (#963)", async () => {
      const PAPER = { id: "p-1", title: "A paper", has_pdf: true, has_text: true };
      const gathering = { checkpoint: "gather.upload", status: "not_started" as const, protocol_version: 1, papers: 2 };
      const current = { status: status({ ...gathering, search: false, job: { ...DRAFTING, name: "draft queries", stage: "gather.upload" } }) };
      const job = { ended: false };
      const base = withJob(current, job);
      mockApi((method, path, body) => {
        if (path === "/projects/demo/papers") return [200, { papers: [PAPER] }];
        if (path === "/projects/demo/checkpoints/gather.upload") return [200, { slug: "demo", checkpoint: "gather.upload", papers: [PAPER] }];
        if (path === "/projects/demo/query-help")
          return [200, { databases: [], plan: null, not_run_here: "No query is run here.", can_write: true }];
        return base(method, path, body);
      });
      render(<StageView slug="demo" person="dana" />);
      const next = await screen.findByRole("button", { name: "Next: screen the papers" });
      expect(next).toBeDisabled();
      expect(screen.getByLabelText("PDF files")).toBeDisabled();
      expect(screen.getAllByText(/The agent is still writing your queries\./).length).toBeGreaterThan(0);
      current.status = status({ ...gathering, search: false, job: null });
      job.ended = true;
      await waitFor(() => expect(next).toBeEnabled(), { timeout: 4000 });
      expect(screen.getByLabelText("PDF files")).toBeEnabled();
      expect(screen.queryByText(/The agent is still writing your queries\./)).toBeNull();
    });

    it("says a refusal plainly, reads the status again and then waits for the job", async () => {
      const current = { status: status() };
      const job = { ended: false };
      const base = withJob(current, job);
      mockApi((method, path, body) => {
        if (method === "POST" && path.endsWith("/approve")) {
          current.status = status({ job: DRAFTING }); // it began after the page was read
          return [409, { detail: BUSY }];
        }
        return base(method, path, body);
      });
      render(<StageView slug="demo" person="dana" />);
      const approve = await screen.findByRole("button", { name: "Approve scoping" });
      await userEvent.click(approve);
      expect(await screen.findByText(/still writing the draft/)).toBeInTheDocument(); // the new status is in
      expect(screen.getByRole("alert")).toHaveTextContent(BUSY); // and did not wipe the reason
      expect(approve).toBeDisabled();
      job.ended = true;
      current.status = status();
      await waitFor(() => expect(approve).toBeEnabled(), { timeout: 3000 });
      await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument()); // over with the job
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
    const area = screen.getByLabelText("Protocol text"); // no structured protocol: opens as text
    expect(area).toHaveValue(PROTOCOL);
    await userEvent.clear(area);
    await userEvent.type(area, "review_question: x");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid protocol");
    expect(screen.getByLabelText("Protocol text")).toHaveValue("review_question: x");
    await userEvent.click(screen.getByRole("button", { name: "Save as new version" }));
    await waitFor(() => expect(screen.queryByLabelText("Protocol text")).not.toBeInTheDocument());
    const put = calls.filter((c) => c.method === "PUT").at(-1);
    expect(put?.body).toEqual({ by: "dana", text: "review_question: x" });
  });

  it("edits the draft with the form and saves it as JSON", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    mockApi((method, path, body) => {
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED }];
      }
      if (method === "PUT") return [200, { edited: "scoping", protocol_version: 2, status: "awaiting_review" }];
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    const save = screen.getByRole("button", { name: "Save as new version" });
    expect(save).toBeDisabled(); // nothing changed yet
    await userEvent.click(screen.getByRole("button", { name: "Add an exclusion criterion" }));
    await userEvent.type(screen.getByLabelText("E1 text"), "Not in English");
    await userEvent.click(save);
    expect(await screen.findByText("Saved as protocol v2.")).toBeInTheDocument();
    const put = calls.find((c) => c.method === "PUT");
    const sent = put?.body as { by: string; text: string };
    expect(sent.by).toBe("dana");
    expect(JSON.parse(sent.text).exclusion).toEqual([{ id: "E1", text: "Not in English" }]);
  });

  it("lets the person write the protocol without the agent", async () => {
    const current = { status: status({ status: "not_started" }) };
    mockApi((method, path, body) => {
      if (method === "GET" && path === "/projects/demo") return [200, current.status];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
        return [200, { slug: "demo", checkpoint: "scoping", version: null }];
      if (method === "PUT") {
        current.status = status({ status: "awaiting_review" });
        return [200, { edited: "scoping", protocol_version: 1, status: "awaiting_review" }];
      }
      if (method === "GET") return [200, {}]; // the interview and direction panels: nothing yet
      return [404, { detail: `unexpected ${method} ${path} ${JSON.stringify(body)}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Write the protocol yourself" }));
    const save = screen.getByRole("button", { name: "Save for review" });
    expect(save).toBeDisabled(); // blank: no review question, Q1 empty
    expect(screen.getByLabelText("Before saving")).toHaveTextContent("Write the review question.");
    await userEvent.type(screen.getByLabelText("Review question"), "How is synthetic text evaluated?");
    await userEvent.type(screen.getByLabelText("Q1 text"), "Which generator?");
    await userEvent.click(screen.getByRole("button", { name: "Add an inclusion criterion" }));
    await userEvent.type(screen.getByLabelText("I1 text"), "Generates text");
    await userEvent.click(save);
    expect(await screen.findByText(/Saved as protocol v1\. Check it, then approve it below\./)).toBeInTheDocument();
    const sent = JSON.parse((calls.find((c) => c.method === "PUT")?.body as { text: string }).text);
    expect(sent.review_question).toBe("How is synthetic text evaluated?");
    expect(sent.questions).toEqual([
      { id: "Q1", text: "Which generator?", answer_type: "text", categories: [], kind: "extract", serves: [], source: "user" },
    ]);
    expect(sent.inclusion).toEqual([{ id: "I1", text: "Generates text" }]);
  });

  /** Scoping at `current.status` with the given draft; PUT answers from `put`, then everything else is empty. */
  function writing(current: { status: ProjectStatus }, shown: object, put: () => [number, unknown]): Handler {
    return (method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, current.status];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping") return [200, shown];
      if (method === "GET" && path === "/projects/demo/checkpoints/project")
        return [200, { slug: "demo", checkpoint: "project", review_type: "scoping", settings: {} }];
      if (method === "PUT") return put();
      if (method === "GET") return [200, {}];
      return [404, { detail: `unexpected ${method} ${path}` }];
    };
  }

  it("shows Scoping's parts as tabs while scoping is in hand: Protocol, Directions, Sources (H14-1d)", async () => {
    const current = { status: status({ status: "not_started", papers: 3 }) };
    mockApi(writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]));
    render(<StageView slug="demo" person="dana" />);
    const row = await screen.findByRole("tablist", { name: "Scoping" });
    expect(within(row).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Protocol", "Directions", "Sources 3"]);
    expect(within(row).getByRole("tab", { name: "Protocol" })).toHaveAttribute("aria-selected", "true");
    // each part is in its own panel; the ones not selected are drawn but hidden
    const protocol = screen.getByRole("tabpanel", { name: "Protocol" });
    expect(within(protocol).getByRole("button", { name: "Write the protocol yourself" })).toBeInTheDocument();
    expect(screen.queryByRole("tabpanel", { name: "Directions" })).not.toBeInTheDocument();
    await userEvent.click(within(row).getByRole("tab", { name: "Directions" }));
    const directions = screen.getByRole("tabpanel", { name: "Directions" });
    expect(directions).toBeVisible();
    expect(screen.queryByRole("button", { name: "Write the protocol yourself" })).not.toBeInTheDocument();
    await userEvent.keyboard("{ArrowRight}"); // from the Directions tab, which has the cursor
    const sources = screen.getByRole("tabpanel", { name: /^Sources/ });
    expect(await within(sources).findByRole("heading", { name: /^Your papers/ })).toBeInTheDocument();
  });

  it("keeps what was typed under Protocol across a visit to another tab (H14-1d)", async () => {
    const current = { status: status({ status: "not_started" }) };
    mockApi(writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]));
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Write the protocol yourself" }));
    await userEvent.type(screen.getByLabelText("Review question"), "Why so?");
    await userEvent.click(screen.getByRole("tab", { name: /^Sources/ }));
    expect(screen.queryByRole("button", { name: "Save for review" })).not.toBeInTheDocument(); // hidden, still drawn
    await userEvent.click(screen.getByRole("tab", { name: "Protocol" }));
    expect(screen.getByLabelText("Review question")).toHaveValue("Why so?");
  });

  it("has the decision bar under every tab, and Edit protocol in the protocol's own head (H14-1d)", async () => {
    const current = { status: status({ status: "awaiting_review", protocol_version: 0 }) };
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    mockApi(writing(current, shown, () => [500, {}]));
    render(<StageView slug="demo" person="dana" />);
    for (const tab of ["Directions", /^Sources/, "Protocol"]) {
      await userEvent.click(await screen.findByRole("tab", { name: tab }));
      const bar = screen.getByRole("group", { name: "Your decision" });
      expect(within(bar).getByRole("button", { name: "Approve scoping" })).toBeVisible();
    }
    // with a draft to check the bar is one line: Approve, the note, Send back, and what approving
    // records; Edit protocol is in the head of the protocol it edits
    const bar = screen.getByRole("group", { name: "Your decision" });
    expect(bar).toHaveClass("slim");
    expect(within(bar).queryByRole("button", { name: "Edit protocol" })).not.toBeInTheDocument();
    expect(within(bar).getByText("Your approval is recorded with your name.")).toBeInTheDocument();
    expect(within(bar).getByLabelText("Note for the agent")).toHaveAttribute("placeholder", "Not right yet? Write a note for the agent");
    const doc = screen.getByRole("article");
    expect(within(doc).getByRole("heading", { name: "Protocol v1" })).toBeInTheDocument();
    await userEvent.click(within(doc).getByRole("button", { name: "Edit protocol" }));
    expect(screen.getByRole("button", { name: "Save as new version" })).toBeVisible();
    // while the form is open there is no second way in
    expect(screen.queryByRole("button", { name: "Edit protocol" })).not.toBeInTheDocument();
  });

  it("shows the Protocol tab when a draft is started from a direction, where the draft will arrive (H14-1d)", async () => {
    const current = { status: status({ status: "not_started" }) };
    const served = writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]);
    const direction = {
      id: "D1",
      title: "Wellbeing",
      review_question: "How do chatbots affect wellbeing?",
      finds: "Effects on wellbeing.",
      helps: "Counsellors.",
      scope: "broad",
      query: "chatbot AND wellbeing",
      pilot: { database: "openalex", total: null, reason: null, examples: [] },
    };
    mockApi((method, path, body) => {
      if (path.endsWith("/checkpoints/scoping/directions")) return [200, { version: 1, request: null, notes: null, directions: [direction] }];
      if (method === "POST" && path.endsWith("/directions/D1/draft")) return [202, { job_id: "job-1" }];
      if (path.endsWith("/jobs/job-1")) return [200, { job_id: "job-1", state: "running" }];
      return served(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("tab", { name: "Directions" }));
    await userEvent.click(await screen.findByRole("button", { name: "Draft this" }));
    await waitFor(() => expect(screen.getByRole("tab", { name: "Protocol" })).toHaveAttribute("aria-selected", "true"));
    expect(screen.getByText('Drafting the protocol for "Wellbeing".')).toBeInTheDocument();
  });

  it("reads the review again at once when directions are explored, not after the event burst (#902)", async () => {
    const current = { status: status({ status: "not_started" }) };
    const served = writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]);
    mockApi((method, path, body) => {
      if (path.endsWith("/checkpoints/scoping/directions")) return [200, { version: null, request: null, notes: null, directions: [] }];
      if (method === "POST" && path.endsWith("/checkpoints/scoping/explore")) return [202, { job_id: "job-1" }];
      if (path.endsWith("/jobs/job-1")) return [200, { job_id: "job-1", state: "running" }];
      return served(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("tab", { name: "Directions" }));
    const reads = () => calls.filter((c) => c.method === "GET" && c.path === "/projects/demo").length;
    const before = reads();
    await userEvent.click(await screen.findByRole("button", { name: "Explore directions" }));
    // no event is sent, so only the person's own action can cause this read
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
  });

  it("says a refusal on the page when the protocol form is open under a tab that is not shown (H14-1d)", async () => {
    const current = { status: status({ status: "awaiting_review", protocol_version: 0 }) };
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    const served = writing(current, shown, () => [500, {}]);
    mockApi((method, path, body) =>
      method === "POST" && path.endsWith("/send-back") ? [409, { detail: "the draft changed: read it again" }] : served(method, path, body),
    );
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    await userEvent.click(screen.getByRole("tab", { name: /^Sources/ })); // the form is now out of sight
    await userEvent.type(screen.getByLabelText("Note for the agent"), "Narrow the years");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    // the form has its own copy, out of sight under Protocol: the page shows one that can be seen
    const said = await screen.findAllByText("the draft changed: read it again");
    const inSight = said.filter((message) => message.closest("[hidden]") === null);
    expect(inSight).toHaveLength(1);
    expect(inSight[0]).toHaveAttribute("role", "alert");
  });

  it("keeps a line half typed in the interview outline across a look at another stage (H14-1d)", async () => {
    const current = { status: status({ status: "not_started" }) };
    const served = writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]);
    mockApi((method, path, body) =>
      path.endsWith("/checkpoints/scoping/understanding")
        ? [200, { understanding: [{ label: "Years", value: "2020 to date" }], ready: false, pending: false }]
        : served(method, path, body),
    );
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add a line" }));
    await userEvent.type(screen.getByLabelText("What it is about"), "Language");
    await userEvent.click(screen.getByRole("button", { name: "Project" }));
    await screen.findByRole("heading", { level: 1, name: "Project settings" });
    expect(screen.getByLabelText("What it is about")).not.toBeVisible(); // hidden, still drawn
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(screen.getByLabelText("What it is about")).toBeVisible();
    expect(screen.getByLabelText("What it is about")).toHaveValue("Language");
  });

  it("has no tab row on the Project page or on Scoping once scoping is over (H14-1d)", async () => {
    const current = { status: status({ checkpoint: "gather.upload", status: "not_started", protocol_version: 1 }) };
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    const served = writing(current, shown, () => [500, {}]);
    mockApi((method, path, body) =>
      path.endsWith("/protocol/amendments") ? [200, { amendments: [] }] : served(method, path, body),
    );
    render(<StageView slug="demo" person="dana" />);
    await screen.findByRole("heading", { level: 1, name: "Gather papers" });
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    await screen.findByRole("heading", { level: 1, name: "Scoping" });
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByRole("tabpanel")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Project" }));
    await screen.findByRole("heading", { level: 1, name: "Project settings" });
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
  });

  it("says what was spent in cents (H14-4)", () => {
    expect(spentLabel(0)).toBe("$0.00 spent");
    expect(spentLabel(0.001)).toBe("under $0.01 spent");
    expect(spentLabel(0.0412)).toBe("$0.04 spent");
    expect(spentLabel(12.5)).toBe("$12.50 spent");
  });

  it("keeps a notice while the review is where the action took it, and drops it once the review moves on", async () => {
    let now = status({ checkpoint: "project" });
    mockApi((_method, path) => {
      if (path.endsWith("/approve")) {
        now = status({ checkpoint: "scoping", status: "not_started" });
        return [200, now];
      }
      if (path === "/projects/demo") return [200, now];
      if (path === "/projects/demo/checkpoints/project") {
        return [200, { slug: "demo", checkpoint: "project", name: "Demo review", review_type: "scoping", settings: {} }];
      }
      if (path === "/projects/demo/checkpoints/scoping") return [200, { slug: "demo", checkpoint: "scoping", version: null }];
      return [200, {}];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Start scoping" }));
    expect(await screen.findByText("Approved. Scoping is next.")).toBeInTheDocument();
    // the page has loaded again and shows Scoping, not started: the notice is about this
    await screen.findByRole("heading", { level: 1, name: "Scoping" });
    await screen.findByText("Scoping · not started");
    expect(screen.getByText("Approved. Scoping is next.")).toBeInTheDocument();
    // the agent starts drafting: the review has moved on, and the notice is out of date
    now = status({ checkpoint: "scoping", status: "drafting" });
    act(() => FakeEventSource.emit("stage.start_drafting"));
    await screen.findByText("Scoping · agent drafting");
    await waitFor(() => expect(screen.queryByText("Approved. Scoping is next.")).not.toBeInTheDocument());
  });

  it("drops a notice when the review moved on again before the page loaded at all (#793)", async () => {
    // the approval takes the review to Scoping, not started, and the agent starts drafting at once:
    // the first load the page completes already shows drafting, which is not where the approval went
    let now = status({ checkpoint: "project" });
    mockApi((_method, path) => {
      if (path.endsWith("/approve")) {
        now = status({ checkpoint: "scoping", status: "drafting" }); // the next move, before any load
        return [200, { approved: "project", checkpoint: "scoping", status: "not_started", done: false, brief_version: null }];
      }
      if (path === "/projects/demo") return [200, now];
      if (path === "/projects/demo/checkpoints/project") {
        return [200, { slug: "demo", checkpoint: "project", name: "Demo review", review_type: "scoping", settings: {} }];
      }
      if (path === "/projects/demo/checkpoints/scoping") return [200, { slug: "demo", checkpoint: "scoping", version: null }];
      return [200, {}];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Start scoping" }));
    await screen.findByText("Scoping · agent drafting");
    // gone with that load, not left until the timer as though drafting were where it went (before
    // #793 it stayed the full six seconds)
    await waitFor(() => expect(screen.queryByText("Approved. Scoping is next.")).not.toBeInTheDocument(), { timeout: 2000 });
  });

  it("drops a send-back's notice when the agent is already drafting again before the page loads (#793)", async () => {
    let now = status({ checkpoint: "scoping", status: "awaiting_review" });
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    mockApi((_method, path) => {
      if (path.endsWith("/send-back")) {
        now = status({ checkpoint: "scoping", status: "drafting" }); // the agent took the note at once
        return [200, { checkpoint: "scoping", status: "sent_back" }];
      }
      if (path === "/projects/demo") return [200, now];
      if (path === "/projects/demo/checkpoints/scoping") return [200, shown];
      return [200, {}];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Note for the agent"), "Narrow the years");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    await screen.findByText("Scoping · agent drafting");
    await waitFor(() => expect(screen.queryByText("Sent back. The agent has your note.")).not.toBeInTheDocument(), { timeout: 2000 });
  });

  it("drops a notice when the review comes back to the status it was at (sent back, then drafted again)", async () => {
    // scoping awaiting review → (sent back) sent_back → (the agent's next draft) awaiting review
    let now = status({ checkpoint: "scoping", status: "awaiting_review" });
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    mockApi((_method, path) => {
      if (path.endsWith("/send-back")) {
        now = status({ checkpoint: "scoping", status: "sent_back" });
        return [200, now];
      }
      if (path === "/projects/demo") return [200, now];
      if (path === "/projects/demo/checkpoints/scoping") return [200, shown];
      return [200, {}];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Note for the agent"), "Narrow the years");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    const said = "Sent back. The agent has your note.";
    expect(await screen.findByText(said)).toBeInTheDocument();
    await screen.findByText("Scoping · sent back"); // where the action took the review
    expect(screen.getByText(said)).toBeInTheDocument();
    now = status({ checkpoint: "scoping", status: "awaiting_review" }); // the next draft is in
    act(() => FakeEventSource.emit("stage.submit"));
    await screen.findByText("Scoping · waiting for you");
    await waitFor(() => expect(screen.queryByText(said)).not.toBeInTheDocument());
  });

  it("drops a notice from an action that moved nothing at the review's first move", async () => {
    // "Added. Saved as protocol v2." leaves the review awaiting review; approving elsewhere moves it
    let now = status({ checkpoint: "scoping", status: "awaiting_review" });
    const text = `${PROTOCOL.trimEnd()}\nsuggestions:\n- id: S1\n  kind: exclusion\n  text: Only a model card\n  answer_type: text\n`;
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text };
    mockApi((method, path) => {
      if (method === "POST" && path.includes("/suggestions/")) return [200, { protocol_version: 2 }];
      if (path === "/projects/demo") return [200, now];
      if (path === "/projects/demo/checkpoints/scoping") return [200, shown];
      return [200, {}];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add: Only a model card" }));
    const said = "Added. Saved as protocol v2.";
    expect(await screen.findByText(said)).toBeInTheDocument();
    await waitFor(() => expect(calls.filter((c) => c.path === "/projects/demo").length).toBeGreaterThan(1));
    expect(screen.getByText(said)).toBeInTheDocument(); // the page loaded again: still the same place
    now = status({ checkpoint: "gather.upload", status: "not_started", protocol_version: 2 }); // approved in another tab
    act(() => FakeEventSource.emit("stage.approve"));
    await screen.findByText("Gather: upload · not started");
    await waitFor(() => expect(screen.queryByText(said)).not.toBeInTheDocument());
  });

  it("keeps the unsaved protocol when the person looks at another stage and comes back", async () => {
    const current = { status: status({ status: "not_started" }) };
    mockApi(writing(current, { slug: "demo", checkpoint: "scoping", version: null }, () => [500, {}]));
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Write the protocol yourself" }));
    await userEvent.type(screen.getByLabelText("Review question"), "Why so?");
    await userEvent.click(screen.getByRole("button", { name: "Project" }));
    expect(screen.queryByRole("button", { name: "Save for review" })).not.toBeInTheDocument(); // hidden, still mounted
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(screen.getByLabelText("Review question")).toHaveValue("Why so?");
    expect(screen.getByRole("button", { name: "Save for review" })).toBeVisible();
  });

  it("writes from the last draft after a send back, keeps it on a refusal, and closes when an agent drafts", async () => {
    const current = { status: status({ status: "sent_back", protocol_version: 0 }) };
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL, protocol: STRUCTURED };
    mockApi(writing(current, shown, () => [422, { detail: "invalid protocol: no inclusion" }]));
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText(/starting from the last draft/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Write the protocol yourself" }));
    expect(screen.getByLabelText("Q1 text")).toHaveValue("How"); // the draft, not a blank form
    await userEvent.type(screen.getByLabelText("Q1 text"), " exactly");
    await userEvent.click(screen.getByRole("button", { name: "Save for review" }));
    const refused = await screen.findByRole("alert");
    expect(refused).toHaveTextContent("no inclusion");
    expect(refused.closest(".protocol-form")).not.toBeNull(); // beside Save, not at the top of a long page
    expect(screen.getByLabelText("Q1 text")).toHaveValue("How exactly");
    act(() => FakeEventSource.emit("stage.send_back")); // a reload while writing is allowed keeps it open
    await waitFor(() => expect(calls.filter((c) => c.path === "/projects/demo").length).toBeGreaterThan(1));
    expect(screen.getByLabelText("Q1 text")).toHaveValue("How exactly");
    current.status = status({ status: "drafting" });
    act(() => FakeEventSource.emit("stage.start_drafting"));
    await waitFor(() => expect(screen.queryByLabelText("Q1 text")).not.toBeInTheDocument());
  });

  it("writes as text after a failure when the last draft cannot be read into the form", async () => {
    const current = { status: status({ status: "failed" }) };
    const shown = { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL };
    mockApi(writing(current, shown, () => [200, { edited: "scoping", protocol_version: 2, status: "awaiting_review" }]));
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Write the protocol yourself" }));
    expect(screen.getByLabelText("Protocol text")).toHaveValue(PROTOCOL);
    await userEvent.click(screen.getByRole("button", { name: "Save for review" }));
    expect(await screen.findByText(/Saved as protocol v2\./)).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ by: "dana", text: PROTOCOL });
  });

  it("shows an error when the project cannot be loaded", async () => {
    mockApi(() => [404, { detail: "no project 'demo'" }]);
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByText("no project 'demo'")).toBeInTheDocument();
  });

  it("shows Gather as Upload alone, ahead, without leaving the protocol (#1005)", async () => {
    const current = { status: status() };
    mockApi(scopingAwaitingReview(current));
    render(<StageView slug="demo" person="dana" />);
    await screen.findByText("Protocol v1");
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    expect(screen.getByRole("heading", { name: "Upload" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Search" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Snowball" })).not.toBeInTheDocument();
    expect(screen.getByText(/Upload opens once the protocol is approved/)).toBeInTheDocument(); // ahead
    expect(screen.queryByText("Protocol v1")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(screen.getByText("Protocol v1")).toBeInTheDocument();
  });

  it("offers to amend the adopted protocol once scoping is approved", async () => {
    const later = status({ checkpoint: "gather.upload", status: "drafting", protocol_version: 1 });
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, later];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
      if (method === "GET" && path === "/projects/demo/protocol/amendments") return [200, { amendments: [] }];
      if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
        return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" view="scoping" onView={() => {}} />);
    await userEvent.click(await screen.findByRole("button", { name: "Amend the protocol" }));
    expect(screen.getByLabelText("Protocol text")).toHaveValue(PROTOCOL); // no structured protocol
    expect(screen.getByText("Protocol v1")).toBeInTheDocument(); // the adopted protocol stays readable
  });

  it("reads the adopted protocol once per change while Scoping is shown, and says when a re-read fails (#324)", async () => {
    const later = status({ checkpoint: "gather.upload", status: "drafting", protocol_version: 1 });
    const reading = { fails: false };
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, later];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
        return reading.fails
          ? [500, { detail: "the server is restarting" }]
          : [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
      if (method === "GET" && path === "/projects/demo/protocol/amendments") return [200, { amendments: [] }];
      if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
        return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    const reads = () => calls.filter((c) => c.method === "GET" && c.path === "/projects/demo/checkpoints/scoping").length;
    render(<StageView slug="demo" person="dana" view="scoping" onView={() => {}} />);
    await userEvent.click(await screen.findByRole("button", { name: "Amend the protocol" }));
    const before = reads();
    act(() => FakeEventSource.emit("protocol.amended")); // recorded: the page reads again
    await waitFor(() => expect(reads()).toBe(before + 1)); // once, not once for each effect
    expect(screen.queryByText(/Could not check the current version/)).toBeNull();
    reading.fails = true;
    act(() => FakeEventSource.emit("protocol.amended"));
    expect(await screen.findByText(/Could not check the current version/)).toBeInTheDocument();
    expect(screen.getByLabelText("Protocol text")).toHaveValue(PROTOCOL); // the edit stays open
    reading.fails = false;
    act(() => FakeEventSource.emit("protocol.amended"));
    await waitFor(() => expect(screen.queryByText(/Could not check the current version/)).toBeNull());
  });

  it("after a refused save reads the protocol again, so the edit can start again from the current version (#324)", async () => {
    const later = status({ checkpoint: "gather.upload", status: "drafting", protocol_version: 1 });
    const adopted = { version: 1, text: PROTOCOL, fails: false };
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, later];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
        return adopted.fails
          ? [500, { detail: "the server is restarting" }]
          : [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: adopted.version, text: adopted.text }];
      if (method === "GET" && path === "/projects/demo/protocol/amendments") return [200, { amendments: [] }];
      if (method === "POST" && path === "/projects/demo/protocol/amendments")
        return [409, { detail: "this amendment was written against protocol v1, but v2 is in force now" }];
      if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
        return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Scoping" }));
    await userEvent.click(await screen.findByRole("button", { name: "Amend the protocol" }));
    // amended elsewhere while the page could not read it: the hint, in the form hidden behind Gather
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    adopted.fails = true;
    act(() => FakeEventSource.emit("protocol.amended"));
    await waitFor(() => expect(screen.getByText(/Could not check the current version/)).toBeInTheDocument());
    adopted.version = 2; // amended elsewhere; the page still cannot read it
    adopted.text = PROTOCOL + "# amended elsewhere\n";
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Narrow it");
    await userEvent.type(screen.getByLabelText("Protocol text"), "# mine\n");
    adopted.fails = false; // readable again, but nothing tells the page to read it
    await userEvent.click(screen.getByRole("button", { name: "Save amendment" }));
    // refused: the page reads the protocol again, and the edit shows as stale with Start again
    expect(await screen.findByText(/The protocol was amended while you were editing/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.getByLabelText("Protocol text")).toHaveValue(adopted.text);
    const posts = calls.filter((c) => c.method === "POST" && c.path === "/projects/demo/protocol/amendments");
    expect((posts[0].body as { base_version?: number }).base_version).toBe(1);
  });

  it("keeps an open amendment across stages and flags one made elsewhere meanwhile", async () => {
    const later = status({ checkpoint: "gather.upload", status: "drafting", protocol_version: 1 });
    const adopted = { text: PROTOCOL };
    mockApi((method, path) => {
      if (method === "GET" && path === "/projects/demo") return [200, later];
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: adopted.text }];
      if (method === "GET" && path === "/projects/demo/protocol/amendments") return [200, { amendments: [] }];
      if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
        return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
      return [404, { detail: `unexpected ${method} ${path}` }];
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Scoping" }));
    await userEvent.click(await screen.findByRole("button", { name: "Amend the protocol" }));
    await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Narrow it");
    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    expect(screen.getByLabelText("Reason for the amendment")).not.toBeVisible(); // hidden, still mounted
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(screen.getByLabelText("Reason for the amendment")).toHaveValue("Narrow it");
    expect(screen.getByLabelText("Protocol text")).toHaveValue(PROTOCOL);

    await userEvent.click(screen.getByRole("button", { name: "Gather" }));
    adopted.text = PROTOCOL + "# amended in another tab\n";
    act(() => FakeEventSource.emit("protocol.amended")); // recorded while the form is hidden
    await waitFor(() =>
      expect(screen.getByText(/The protocol was amended while you were editing/)).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(screen.getByText(/The protocol was amended while you were editing/)).toBeVisible();
    expect(screen.getByLabelText("Reason for the amendment")).toHaveValue("Narrow it");
  });

  it("will not save an edit over a draft saved elsewhere while the form was open", async () => {
    const current = { status: status() };
    const base = scopingAwaitingReview(current);
    const shown = { version: 1, text: PROTOCOL, protocol: STRUCTURED };
    mockApi((method, path, body) => {
      if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: shown.version, text: shown.text, protocol: shown.protocol }];
      }
      return base(method, path, body);
    });
    render(<StageView slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    await userEvent.click(screen.getByRole("button", { name: "Add an exclusion criterion" }));
    await userEvent.type(screen.getByLabelText("E1 text"), "Not in English");
    expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled();
    shown.version = 2; // saved from another tab or the CLI
    shown.protocol = { ...STRUCTURED, review_question: "Why, in v2?" };
    act(() => FakeEventSource.emit("stage.submit"));
    expect(await screen.findByText(/The draft was saved as v2 while you were editing/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save as new version" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.queryByText(/while you were editing/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("E1 text")).not.toBeInTheDocument(); // the person's edit is replaced
    expect(screen.getByLabelText("Review question")).toHaveValue("Why, in v2?"); // by v2
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("offers no separate run control; approval is the decision", async () => {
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
    expect(await screen.findByTestId("position")).toHaveTextContent("Scoping · agent drafting");
    current.status = status();
    act(() => FakeEventSource.emit("stage.submit"));
    await waitFor(() =>
      expect(screen.getByTestId("position")).toHaveTextContent("Scoping · waiting for you"),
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
    expect(screen.getByLabelText("Protocol text")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Note for the agent"), "add cost");
    await userEvent.click(screen.getByRole("button", { name: "Send back" }));
    await waitFor(() => expect(screen.queryByLabelText("Protocol text")).not.toBeInTheDocument());
  });

  it("clears a load error when a later load works", async () => {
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

  describe("loads of the status that overlap (#887)", () => {
    beforeEach(burstsDoNotWait);
    // CI runners are slower than a laptop: the waits here allow 3 s, as DirectionCards' do (#833)
    const WAIT = { timeout: 3000 };
    // Each load reads the status, then the checkpoint's draft. Once held, every draft read waits
    // until the test lets it answer, so a load is still running when the next one starts.
    function overlapping(first: ProjectStatus) {
      let now = first;
      const held: (() => void)[] = [];
      const heldPaths: string[] = [];
      let hold = false;
      calls = [];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (url: string, init?: RequestInit) => {
          const method = init?.method ?? "GET";
          const path = url.replace(/^\/api/, "");
          calls.push({ method, path, body: undefined });
          if (method === "POST" && path.endsWith("/approve")) {
            now = status({ checkpoint: "scoping", status: "not_started" });
            const answer = { approved: "project", checkpoint: "scoping", status: "not_started", done: false, brief_version: null };
            return new Response(JSON.stringify(answer));
          }
          if (path === "/projects/demo") return new Response(JSON.stringify(now));
          const draft = path.match(/^\/projects\/demo\/checkpoints\/([a-z.]+)$/);
          if (draft) {
            const body =
              draft[1] === "project"
                ? { slug: "demo", checkpoint: "project", name: "Demo review", review_type: "scoping", settings: {} }
                : { slug: "demo", checkpoint: draft[1], version: null };
            const answer = () => new Response(JSON.stringify(body));
            if (!hold) return answer();
            heldPaths.push(path);
            return new Promise<Response>((resolve) => held.push(() => resolve(answer())));
          }
          return new Response(JSON.stringify({}));
        }),
      );
      return {
        set: (next: ProjectStatus) => (now = next),
        hold: () => (hold = true),
        held,
        heldPaths,
        /** Let every held read of ``path`` answer. */
        release: (path: string) =>
          heldPaths.forEach((p, i) => {
            if (p === path) held[i]();
          }),
      };
    }

    it("shows a load that completes while a later one is still running", async () => {
      const api = overlapping(status({ status: "not_started" }));
      render(<StageView slug="demo" person="dana" />);
      await screen.findByText("Scoping · not started", {}, WAIT);
      api.hold();
      api.set(status({ status: "awaiting_review" })); // the agent submitted
      act(() => FakeEventSource.emit("stage.submit"));
      await waitFor(() => expect(api.held).toHaveLength(1), WAIT);
      api.set(status({ status: "drafting" })); // and the next move, before the first load ends
      act(() => FakeEventSource.emit("stage.start_drafting"));
      await waitFor(() => expect(api.held).toHaveLength(2), WAIT);
      act(() => api.held[0]()); // the first of the two loads completes; the second still runs
      // before #887 the first load was dropped when the second started, and the page stayed on
      // "not started" for as long as events kept coming faster than a load completed
      expect(await screen.findByText("Scoping · waiting for you", {}, WAIT)).toBeInTheDocument();
      act(() => api.held[1]());
      expect(await screen.findByText("Scoping · agent drafting", {}, WAIT)).toBeInTheDocument();
    });

    it("ignores a load that completes after a later one has been shown", async () => {
      const api = overlapping(status({ status: "not_started" }));
      render(<StageView slug="demo" person="dana" />);
      await screen.findByText("Scoping · not started", {}, WAIT);
      api.hold();
      act(() => FakeEventSource.emit("stage.start_drafting")); // reads "not started"
      await waitFor(() => expect(api.held).toHaveLength(1), WAIT);
      api.set(status({ status: "awaiting_review" }));
      act(() => FakeEventSource.emit("stage.submit")); // reads "awaiting review"
      await waitFor(() => expect(api.held).toHaveLength(2), WAIT);
      act(() => api.held[1]());
      await screen.findByText("Scoping · waiting for you", {}, WAIT);
      act(() => api.held[0]()); // the older answer, late: it must not take the page back
      await act(async () => {
        await Promise.resolve();
      });
      expect(screen.getByText("Scoping · waiting for you")).toBeInTheDocument();
      expect(screen.queryByText("Scoping · not started")).not.toBeInTheDocument();
    });

    it("keeps an action's notice when a load started before the action completes after it", async () => {
      const api = overlapping(status({ checkpoint: "project" }));
      render(<StageView slug="demo" person="dana" />);
      const approve = await screen.findByRole("button", { name: "Start scoping" }, WAIT);
      api.hold();
      act(() => FakeEventSource.emit("brief.updated")); // a load that reads the review before the approval
      await waitFor(() => expect(api.heldPaths).toContain("/projects/demo/checkpoints/project"), WAIT);
      await userEvent.click(approve);
      const said = "Approved. Scoping is next.";
      expect(await screen.findByText(said, {}, WAIT)).toBeInTheDocument();
      // the approval's own reload, held too
      await waitFor(() => expect(api.heldPaths).toContain("/projects/demo/checkpoints/scoping"), WAIT);
      act(() => api.release("/projects/demo/checkpoints/project")); // the old load completes
      await act(async () => {
        await Promise.resolve();
      });
      // it started before the notice was said, so it cannot judge it (R1-1 of #889)
      expect(screen.getByText(said)).toBeInTheDocument();
      act(() => api.release("/projects/demo/checkpoints/scoping"));
      await screen.findByText("Scoping · not started", {}, WAIT); // where the approval took the review
      expect(screen.getByText(said)).toBeInTheDocument();
      api.set(status({ checkpoint: "scoping", status: "drafting" })); // the review moves on
      const before = api.heldPaths.length;
      act(() => FakeEventSource.emit("stage.start_drafting"));
      // the event's reload starts once its burst is over (H14-3c): wait for that read to be held
      await waitFor(() => expect(api.heldPaths.length).toBeGreaterThan(before), WAIT);
      act(() => api.release("/projects/demo/checkpoints/scoping"));
      await screen.findByText("Scoping · agent drafting", {}, WAIT);
      await waitFor(() => expect(screen.queryByText(said)).not.toBeInTheDocument(), WAIT);
    });
  });

  describe("overlapping reads of a past stage and the kept draft (#890)", () => {
    beforeEach(burstsDoNotWait);
    it("shows the kept scoping draft that comes while a later read runs, and not one that comes after a later answer", async () => {
      const later = status({ checkpoint: "gather.upload", status: "drafting", protocol_version: 1 });
      const amended = PROTOCOL + "# amended in another tab\n";
      mockApi((method, path) => {
        if (method === "GET" && path === "/projects/demo") return [200, later];
        if (method === "GET" && path === "/projects/demo/checkpoints/scoping")
          return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
        if (method === "GET" && path === "/projects/demo/protocol/amendments") return [200, { amendments: [] }];
        if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
          return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
        return [404, { detail: `unexpected ${method} ${path}` }];
      });
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("button", { name: "Scoping" }));
      await userEvent.click(await screen.findByRole("button", { name: "Amend the protocol" }));
      await userEvent.type(screen.getByLabelText("Reason for the amendment"), "Narrow it");
      await userEvent.click(screen.getByRole("button", { name: "Gather" }));
      // from here the kept copy's reads are held; each answers with the text given here
      const answer = vi.mocked(fetch).getMockImplementation()!;
      const texts = [amended, amended, PROTOCOL, amended];
      const held: (() => void)[] = [];
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        if (url !== "/api/projects/demo/checkpoints/scoping") return answer(url, init);
        const text = texts[held.length];
        return new Promise<Response>((resolve) =>
          held.push(() => resolve(new Response(JSON.stringify({ slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text })))),
        );
      });
      const stale = /The protocol was amended while you were editing/;
      act(() => FakeEventSource.emit("protocol.amended"));
      await waitFor(() => expect(held).toHaveLength(1));
      act(() => FakeEventSource.emit("agent.run")); // a second read starts while the first runs
      await waitFor(() => expect(held).toHaveLength(2));
      await act(async () => held[0]()); // the first answers while the second still runs
      await waitFor(() => expect(screen.getByText(stale)).toBeInTheDocument());
      await act(async () => held[1]());
      act(() => FakeEventSource.emit("agent.run"));
      await waitFor(() => expect(held).toHaveLength(3));
      act(() => FakeEventSource.emit("agent.run"));
      await waitFor(() => expect(held).toHaveLength(4));
      await act(async () => held[3]()); // the later read answers first: still amended
      await act(async () => held[2]()); // an earlier answer, the old text, comes after it: not taken
      await act(async () => {});
      expect(screen.getByText(stale)).toBeInTheDocument();
    });

    it("shows an answer that comes while a later read runs, and not one that comes after a later answer", async () => {
      const two = "You, blind to the agent; disagreements adjudicated";
      const held: (() => void)[] = [];
      const reviewers = [1, 2, 2, 1];
      mockApi((_method, path) => {
        if (path === "/projects/demo") return [200, status({ status: "not_started" })];
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: null }];
      });
      const answer = vi.mocked(fetch).getMockImplementation()!;
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        if (url !== "/api/projects/demo/checkpoints/project") return answer(url, init);
        const value = reviewers[held.length];
        return new Promise<Response>((resolve) =>
          held.push(() =>
            resolve(
              new Response(JSON.stringify({ slug: "demo", checkpoint: "project", review_type: "scoping", settings: { reviewers: value } })),
            ),
          ),
        );
      });
      render(<StageView slug="demo" person="dana" />);
      await userEvent.click(await screen.findByRole("button", { name: "Project" }));
      await waitFor(() => expect(held).toHaveLength(1));
      act(() => FakeEventSource.emit("stage.approve")); // a second read starts while the first runs
      await waitFor(() => expect(held).toHaveLength(2), { timeout: 3000 });
      await act(async () => held[0]()); // the first answers while the second still runs
      expect(await screen.findByText("One person")).toBeInTheDocument();
      await act(async () => held[1]());
      expect(await screen.findByText(two)).toBeInTheDocument();
      act(() => FakeEventSource.emit("stage.approve"));
      await waitFor(() => expect(held).toHaveLength(3), { timeout: 3000 });
      act(() => FakeEventSource.emit("stage.approve"));
      await waitFor(() => expect(held).toHaveLength(4), { timeout: 3000 });
      await act(async () => held[3]()); // the later read answers first: one person
      expect(await screen.findByText("One person")).toBeInTheDocument();
      await act(async () => held[2]()); // the earlier one comes after it: not shown
      expect(screen.getByText("One person")).toBeInTheDocument();
      expect(screen.queryByText(two)).toBeNull();
    });
  });

  describe("quiet live updates (H14-3c)", () => {
    it("reads the review once more, not once per burst, while a read is still unanswered (#986)", async () => {
      let version = 1;
      const held: (() => void)[] = [];
      let hold = false;
      mockApi((method, path) => {
        if (method === "GET" && path === "/projects/demo") return [200, status({ status: "drafting", protocol_version: version })];
        return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: null }];
      });
      const answer = vi.mocked(fetch).getMockImplementation()!;
      let asked = 0;
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        if (url !== "/api/projects/demo") return answer(url, init);
        asked += 1;
        if (hold) await new Promise<void>((resolve) => held.push(resolve));
        return answer(url, init);
      });
      render(<StageView slug="demo" person="dana" />);
      await screen.findByText("protocol v1");
      hold = true;
      asked = 0;
      for (let burst = 0; burst < 5; burst += 1) {
        act(() => FakeEventSource.emit("agent.run"));
        await act(() => new Promise((resolve) => setTimeout(resolve, 300))); // past BURST_QUIET_MS
      }
      expect(asked).toBe(1); // five bursts: the first is being answered, the others wait as one
      version = 2;
      hold = false;
      await act(async () => held.forEach((go) => go()));
      expect(await screen.findByText("protocol v2")).toBeInTheDocument();
      await waitFor(() => expect(asked).toBe(2));
      await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
      expect(asked).toBe(2);
    });

    it("reads the review once for a burst of events, not once per event", async () => {
      const at = status({ checkpoint: "gather.upload", status: "drafting" });
      mockApi((method, path) => {
        if (method === "GET" && path === "/projects/demo") return [200, at];
        if (method === "GET" && path === "/projects/demo/checkpoints/gather.upload")
          return [200, { slug: "demo", checkpoint: "gather.upload", papers: [] }];
        return [200, {}];
      });
      render(<StageView slug="demo" person="dana" />);
      await screen.findByTestId("position"); // the review is shown (not its pill's words, #901)
      const reads = () => calls.filter((c) => c.method === "GET" && c.path === "/projects/demo").length;
      await waitFor(() => expect(reads()).toBeGreaterThan(0));
      const before = reads();
      // an agent run records several events within a moment, each its own message on the stream
      for (const kind of ["job.queued", "agent.run", "agent.run", "stage.submit", "job.done"]) {
        act(() => FakeEventSource.emit(kind));
        await act(async () => {}); // each event drawn on its own: a read per event would start here
      }
      await waitFor(() => expect(reads()).toBe(before + 1));
      await new Promise((resolve) => setTimeout(resolve, 600)); // past the burst: no read per event
      expect(reads()).toBe(before + 1);
    });
  });
});
