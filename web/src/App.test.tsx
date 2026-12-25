import { render, screen, waitFor } from "@testing-library/react";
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
    expect(window.location.hash).toBe("");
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
    expect(window.location.pathname).toBe("/");
    expect(screen.getByRole("button", { name: "ui-preview" })).toBeInTheDocument();
  });
});

/** A scoping review whose protocol is approved and whose Gather stage has not started. */
function stubReview(checkpoint = "gather.upload", state = "not_started") {
  const status = {
    ...PROJECT,
    checkpoint,
    status: state,
    checkpoints: ["project", "scoping", "gather.upload", "filter", "review", "synthesis"],
  };
  return stubFetch((method, path) => {
    if (path === "/projects") return [200, { projects: ["demo", "other"] }];
    if (method === "GET" && path === "/projects/demo") return [200, status];
    if (method === "GET" && path === "/projects/other") return [200, { ...status, slug: "other", name: "Other review" }];
    if (path.endsWith("/chat")) return [200, { messages: [] }];
    if (method === "GET" && path.endsWith("/checkpoints/scoping")) {
      return [200, { slug: "demo", checkpoint: "scoping", document: "protocol", version: 1, text: PROTOCOL }];
    }
    if (method === "GET" && path.includes("/checkpoints/")) return [200, { slug: "demo", checkpoint }];
    return [404, { detail: `not in this test: ${method} ${path}` }];
  });
}

const stageHeading = (name: string) => screen.findByRole("heading", { level: 1, name });

/** Back or Forward, as the browser does it: the address changes, then `popstate` is fired. */
async function travel(step: () => void, path: string) {
  step();
  await waitFor(() => expect(window.location.pathname).toBe(path));
}

describe("addresses (H14-1b)", () => {
  it("shows the stage a review's address names, and the stage the review is at without one", async () => {
    stubReview();
    window.history.replaceState(null, "", "/reviews/demo/scoping");
    const { unmount } = render(<App />);
    expect(await stageHeading("Scoping")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Scoping" })).toHaveAttribute("aria-pressed", "true");
    unmount();
    window.history.replaceState(null, "", "/reviews/demo");
    render(<App />);
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
  });

  it("puts a chosen stage in the address, and Back and Forward move between stages, reviews and home", async () => {
    stubReview();
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Demo review" }));
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo");
    await userEvent.click(screen.getByRole("button", { name: "Scoping" }));
    expect(window.location.pathname).toBe("/reviews/demo/scoping");
    expect(await stageHeading("Scoping")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Literate" }));
    expect(window.location.pathname).toBe("/");
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();

    await travel(() => window.history.back(), "/reviews/demo/scoping");
    expect(await stageHeading("Scoping")).toBeInTheDocument();
    await travel(() => window.history.back(), "/reviews/demo");
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    await travel(() => window.history.forward(), "/reviews/demo/scoping");
    expect(await stageHeading("Scoping")).toBeInTheDocument();
    await travel(() => window.history.go(-2), "/");
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
  });

  it.each(["#demo", "#/demo"])("opens the review of an old link (/%s) and rewrites the address in place", async (hash) => {
    stubReview();
    window.history.replaceState(null, "", `/${hash}`);
    const entries = window.history.length;
    render(<App />);
    expect(screen.queryByRole("heading", { name: "New review" })).not.toBeInTheDocument(); // home never flashes
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(window.location.hash).toBe("");
    expect(window.history.length).toBe(entries); // replaced, so Back does not return to the old link
  });

  it("follows an old link typed into the address while the app is open", async () => {
    stubReview();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
    window.location.hash = "#demo";
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    expect(window.location.pathname + window.location.hash).toBe("/reviews/demo");
  });

  it("shows the home page for a malformed hash instead of failing", async () => {
    stubFetch(() => [200, { projects: ["demo"] }]);
    window.history.replaceState(null, "", "/#%");
    render(<App />);
    expect(await screen.findByText("New review")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
  });

  it("sends a stage the review's type does not use to the review's own address, with a note", async () => {
    stubReview();
    window.history.replaceState(null, "", "/reviews/demo/appraisal");
    const entries = window.history.length;
    render(<App />);
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    expect(await screen.findByRole("status")).toHaveTextContent(
      "This review has no Appraisal stage. Showing where the review is.",
    );
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(window.history.length).toBe(entries);
  });

  it("shows a review where it is at /done until the review is complete", async () => {
    stubReview();
    window.history.replaceState(null, "", "/reviews/demo/done");
    const { unmount } = render(<App />);
    expect(await stageHeading("Gather papers")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo/done");
    unmount();
    stubReview("done");
    render(<App />);
    expect(await stageHeading("Review complete")).toBeInTheDocument();
  });

  it("stays where the person went when an approval is answered after they left the review", async () => {
    let answer: (response: Response) => void = () => {};
    const served = stubReview("scoping", "awaiting_review");
    const fetchMock = vi.fn((url: string, init?: RequestInit) =>
      init?.method === "POST" && url.endsWith("/checkpoints/scoping/approve")
        ? new Promise<Response>((resolve) => (answer = resolve))
        : served(url, init),
    );
    vi.stubGlobal("fetch", fetchMock);
    window.history.replaceState(null, "", "/reviews/demo");
    render(<App session={{ account: { username: "ana", admin: false }, logOut: () => {} }} />);
    await userEvent.click(await screen.findByRole("button", { name: "Approve scoping" }));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/projects/demo/checkpoints/scoping/approve",
      expect.objectContaining({ method: "POST" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "All reviews" }));
    await userEvent.click(await screen.findByRole("button", { name: "Other review" }));
    expect(window.location.pathname).toBe("/reviews/other");
    const entries = window.history.length;
    answer(
      new Response(JSON.stringify({ approved: "scoping", checkpoint: "gather.upload", status: "not_started", done: false })),
    );
    await new Promise((resolve) => setTimeout(resolve, 50)); // the late answer is handled
    expect(window.location.pathname).toBe("/reviews/other");
    expect(window.history.length).toBe(entries);
  });

  it("says an unknown address was not found, with the path and a way back", async () => {
    stubReview();
    window.history.replaceState(null, "", "/reviews/demo/nowhere");
    render(<App />);
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.getByText("/reviews/demo/nowhere")).toBeInTheDocument();
    const back = screen.getByRole("link", { name: "All reviews" });
    expect(back).toHaveAttribute("href", "/");
    await userEvent.click(back);
    expect(await screen.findByRole("heading", { name: "New review" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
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
