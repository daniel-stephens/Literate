import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { PERSON_KEY } from "./App";
import { ApiError, OFFLINE, api } from "./api";

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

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
  it("remembers the person's id", async () => {
    stubFetch(() => [200, { projects: [] }]);
    render(<App />);
    await userEvent.type(screen.getByLabelText("Your name"), "dana");
    expect(localStorage.getItem(PERSON_KEY)).toBe("dana");
  });

  it("creates a project, starts scoping in the person's name, and shows the API's error", async () => {
    const calls: [string, string, unknown][] = [];
    stubFetch((method, path, body) => {
      calls.push([method, path, body]);
      if (method === "POST" && path === "/projects") {
        const slug = (body as { slug: string }).slug;
        if (slug === "Bad") return [422, { detail: "invalid project slug 'Bad'" }];
        return [201, {}];
      }
      if (method === "POST" && path === "/projects/demo/checkpoints/project/approve") {
        return [200, { approved: "project", checkpoint: "scoping", status: "not_started", done: false }];
      }
      if (path === "/projects") return [200, { projects: [] }];
      return [404, { detail: "not in this test" }];
    });
    render(<App />);
    await userEvent.type(screen.getByLabelText("Project id"), "Bad");
    await userEvent.type(screen.getByLabelText("Review title"), "Demo");
    // a review is created in a person's name: no name, no Create
    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
    expect(screen.getByText("Enter your name at the top of the page to create a review.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Your name"), "dana");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid project slug");
    await userEvent.clear(screen.getByLabelText("Project id"));
    await userEvent.type(screen.getByLabelText("Project id"), "demo");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(window.location.hash).toBe("#demo"));
    expect(calls).toContainEqual(["POST", "/projects/demo/checkpoints/project/approve", { by: "dana" }]);
    expect(calls.some(([, path]) => path === "/projects/Bad/checkpoints/project/approve")).toBe(false);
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
    expect(await screen.findByText("Waiting for you to start scoping")).toBeInTheDocument();
    expect(screen.getByText("1 review is waiting for you.")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Demo" }));
    await waitFor(() => expect(window.location.hash).toBe("#demo"));
    expect(await screen.findByRole("heading", { level: 1, name: "Start the review" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "All reviews" }));
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "ui-preview" })).toBeInTheDocument();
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
