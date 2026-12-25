import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { ApiError, OFFLINE, api } from "./api";

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A project whose scoping protocol awaits the person's review. */
const PROJECT = {
  slug: "demo",
  name: "Demo review",
  review_type: "scoping",
  settings_bundle: "scoping",
  protocol_version: 1,
  checkpoint: "scoping",
  status: "awaiting_review",
  done: false,
  papers: 0,
  decisions: 0,
  answers: 0,
  spent_usd: 0,
  send_back_notes: [],
};

const PROTOCOL = "review_question: Why\nquestions:\n- id: Q1\n  text: How\n";

function stubFetch(handler: (method: string, path: string, body: unknown) => [number, unknown]) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const [code, data] = handler(
      init?.method ?? "GET",
      url.replace(/^\/api/, ""),
      init?.body ? JSON.parse(String(init.body)) : undefined,
    );
    return new Response(JSON.stringify(data), { status: code });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("App", () => {
  it("shows the logged-in name in the header, with no name box (H12-3)", async () => {
    localStorage.setItem("literate.person", "mallory"); // the old box's key is not read
    stubFetch(() => [200, { projects: [] }]);
    render(<App session={{ account: { username: "ana", admin: false }, logOut: () => {} }} />);
    expect(screen.getByText("ana", { selector: "strong" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Your name")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: /name/i })).not.toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Welcome back, ana" })).toBeInTheDocument();
    expect(screen.queryByText(/mallory/)).not.toBeInTheDocument();
  });

  it.each(["owner", "reviewer"] as const)(
    "lets a logged-in %s act with no typing (H12-3)",
    async (role) => {
      window.history.replaceState(null, "", "/reviews/demo");
      const approvals: unknown[] = [];
      stubFetch((method, path, body) => {
        if (path === "/projects") return [200, { projects: ["demo"] }];
        if (method === "GET" && path === "/projects/demo") return [200, { ...PROJECT, role }];
        if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
          return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
        }
        if (method === "POST" && path === "/projects/demo/checkpoints/scoping/approve") {
          approvals.push(body);
          return [200, { approved: "scoping", checkpoint: "gather.upload", status: "not_started", done: false }];
        }
        return [404, { detail: `not in this test: ${method} ${path}` }];
      });
      render(<App session={{ account: { username: "ana", admin: false }, logOut: () => {} }} />);
      const approve = await screen.findByRole("button", { name: "Approve scoping" });
      expect(approve).toBeEnabled();
      await userEvent.click(approve);
      await waitFor(() => expect(approvals).toEqual([{ by: "ana" }]));
    },
  );

  it("creates a project and shows the API's error", async () => {
    stubFetch((method, path, body) => {
      if (method === "POST" && path === "/projects") {
        const slug = (body as { slug: string }).slug;
        if (slug === "Bad") return [422, { detail: "invalid project slug 'Bad'" }];
        return [201, {}];
      }
      if (path === "/projects") return [200, { projects: [] }];
      return [404, { detail: "not in this test" }];
    });
    render(<App />);
    await userEvent.type(screen.getByLabelText("Project id"), "Bad");
    await userEvent.type(screen.getByLabelText("Review title"), "Demo");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid project slug");
    await userEvent.clear(screen.getByLabelText("Project id"));
    await userEvent.type(screen.getByLabelText("Project id"), "demo");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(window.location.pathname).toBe("/reviews/demo"));
  });

  it("fills the project id from the review title until it is edited", async () => {
    stubFetch(() => [200, { projects: [] }]);
    render(<App />);
    await userEvent.type(screen.getByLabelText("Review title"), "LLM evaluation");
    expect(screen.getByLabelText("Project id")).toHaveValue("llm-evaluation");
    await userEvent.type(screen.getByLabelText("Project id"), "-2");
    await userEvent.type(screen.getByLabelText("Review title"), "!");
    expect(screen.getByLabelText("Project id")).toHaveValue("llm-evaluation-2");
  });
});

describe("Projects", () => {
  it("keeps the review list in its own column, under its heading, beside the New review panel", async () => {
    stubFetch((_method, path) => (path === "/projects" ? [200, { projects: ["a", "b", "c"] }] : [404, {}]));
    render(<App />);
    const card = await screen.findByRole("button", { name: "c" });
    // the list is the part that scrolls (index.css); the heading and the panel sit outside it
    const list = card.closest("ul.project-list");
    const column = list?.parentElement;
    expect(column).toHaveClass("reviews");
    expect(column?.firstElementChild).toHaveTextContent("All reviews");
    expect(screen.getByRole("heading", { name: "New review" }).closest(".sheet")?.parentElement).toBe(
      column?.parentElement,
    );
  });

  it("offers Systematic as a working review type and Rapid as settings only (H5-19)", async () => {
    stubFetch(() => [200, { projects: [] }]);
    render(<App />);
    const option = (name: string) => screen.getByRole("radio", { name: new RegExp(`^${name}`) }).closest("label");
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
    expect(option("Systematic")).toHaveTextContent("blind screening at two steps, appraisal and certainty");
    expect(option("Systematic")).not.toHaveTextContent("Settings only");
    expect(option("Rapid")).toHaveTextContent("Settings only for now.");
  });

  it("shows the first-run steps inside the reviews column when there are no reviews", async () => {
    stubFetch(() => [200, { projects: [] }]);
    render(<App />);
    const empty = await screen.findByText("No previous projects.");
    expect(empty.closest(".how")?.parentElement).toHaveClass("reviews");
  });

  it("opens a previous project and can start another", async () => {
    stubFetch((_method, path) => {
      if (path === "/projects") return [200, { projects: ["ui-preview", "demo"] }];
      if (path.endsWith("/chat")) return [200, { messages: [] }];
      if (path === "/projects/demo") {
        return [
          200,
          {
            slug: "demo",
            name: "Demo",
            review_type: "scoping",
            settings_bundle: "scoping",
            protocol_version: 0,
            checkpoint: "project",
            status: "awaiting_review",
            done: false,
            papers: 0,
            decisions: 0,
            answers: 0,
            spent_usd: 0,
            send_back_notes: [],
          },
        ];
      }
      return [200, { slug: "demo", checkpoint: "project", settings: { title: "Demo" } }];
    });
    render(<App />);
    expect(await screen.findByRole("button", { name: "ui-preview" })).toBeInTheDocument();
    expect(await screen.findByText("Waiting for you to approve the settings")).toBeInTheDocument();
    expect(screen.getByText("1 review is waiting for you.")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Demo" }));
    await waitFor(() => expect(window.location.pathname).toBe("/reviews/demo"));
    expect(await screen.findByText("Check the setup, then start")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All reviews" }));
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "ui-preview" })).toBeInTheDocument();
  });
});

/** A scoping review that awaits the person's approval, served for the route tests. */
function stubDemoReview() {
  return stubFetch((method, path) => {
    if (path === "/projects") return [200, { projects: ["demo"] }];
    if (method === "GET" && path === "/projects/demo") return [200, { ...PROJECT, role: "owner" }];
    if (method === "GET" && path === "/projects/demo/checkpoints/scoping") {
      return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
    }
    if (path.endsWith("/chat")) return [200, { messages: [] }];
    return [404, { detail: `not in this test: ${method} ${path}` }];
  });
}

const SESSION = { account: { username: "ana", admin: false }, logOut: () => {} };

describe("App routes (H14-1b)", () => {
  it("opens an old /#slug link as /reviews/slug and drops the hash", async () => {
    stubDemoReview();
    window.location.hash = "#demo";
    render(<App session={SESSION} />);
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(window.location.hash).toBe("");
  });

  it("opens an old link typed while the page is open", async () => {
    stubDemoReview();
    render(<App session={SESSION} />);
    expect(await screen.findByRole("heading", { name: "Welcome back, ana" })).toBeInTheDocument();
    window.location.hash = "#demo";
    expect(await screen.findByRole("button", { name: "Approve scoping" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo");
  });

  it("shows the stage the address names, changes the address when another stage is chosen, and follows Back", async () => {
    stubDemoReview();
    window.history.replaceState(null, "", "/reviews/demo/project");
    render(<App session={SESSION} />);
    const rail = await screen.findByRole("navigation", { name: "Review stages" });
    const stage = (name: string) => within(rail).getByRole("button", { name });
    expect(stage("Project")).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(stage("Scoping"));
    expect(window.location.pathname).toBe("/reviews/demo/scoping");
    expect(stage("Scoping")).toHaveAttribute("aria-pressed", "true");
    act(() => window.history.back());
    await waitFor(() => expect(window.location.pathname).toBe("/reviews/demo/project"));
    await waitFor(() => expect(stage("Project")).toHaveAttribute("aria-pressed", "true"));
  });

  it("shows the stage the review is at when the address names none", async () => {
    stubDemoReview();
    window.history.replaceState(null, "", "/reviews/demo");
    render(<App session={SESSION} />);
    const rail = await screen.findByRole("navigation", { name: "Review stages" });
    expect(within(rail).getByRole("button", { name: "Scoping" })).toHaveAttribute("aria-pressed", "true");
    expect(window.location.pathname).toBe("/reviews/demo");
  });

  it("says a page is not found, keeps its address, and links to all reviews", async () => {
    stubDemoReview();
    window.history.replaceState(null, "", "/reviews/demo/nowhere");
    render(<App session={SESSION} />);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.getByText("/reviews/demo/nowhere")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "Go to all reviews" }));
    expect(window.location.pathname).toBe("/");
    expect(await screen.findByRole("heading", { name: "Welcome back, ana" })).toBeInTheDocument();
  });
});

describe("App with a malformed hash", () => {
  it("shows the project picker instead of failing", async () => {
    stubFetch(() => [200, { projects: ["demo"] }]);
    window.location.hash = "%";
    render(<App />);
    expect(await screen.findByText("New review")).toBeInTheDocument();
  });
});

describe("api", () => {
  it("turns FastAPI validation errors into one message", async () => {
    stubFetch(() => [422, { detail: [{ msg: "Field required" }, { msg: "String too short" }] }]);
    await expect(api.status("demo")).rejects.toEqual(new ApiError(422, "Field required; String too short"));
  });

  it("says the server is not running instead of 'Failed to fetch'", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    await expect(api.status("demo")).rejects.toEqual(new ApiError(0, OFFLINE));
  });

  it("encodes path parts and never sends an approver it was not given", async () => {
    const fetchMock = stubFetch(() => [200, {}]);
    await api.approve("demo", "gather.upload", "dana");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/projects/demo/checkpoints/gather.upload/approve",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ by: "dana" }) }),
    );
  });
});
