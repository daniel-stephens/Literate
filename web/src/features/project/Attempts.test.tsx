import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../App";
import type { AttemptEntry, ProjectStatus } from "../../api";
import { familyOrder } from "./Attempts";

const SESSION = { account: { username: "ana", admin: false }, logOut: () => {} };

const STATUS: ProjectStatus = {
  slug: "demo",
  name: "Demo review",
  review_type: "scoping",
  settings_bundle: "scoping",
  protocol_version: 1,
  checkpoint: "gather.upload",
  status: "not_started",
  done: false,
  papers: 0,
  decisions: 0,
  answers: 0,
  spent_usd: 0,
  send_back_notes: [],
  attempt_of: null,
};

const ENTRY = { made_at: "2026-12-24T10:00:00+00:00", checkpoint: "gather.upload", status: "not_started" } as const;
const FAMILY: AttemptEntry[] = [
  { ...ENTRY, slug: "demo", name: "Demo review", made_by: null, parent: null, point: null },
  { ...ENTRY, slug: "demo-attempt-1", name: "Wider queries", made_by: "ana", parent: "demo", point: 7 },
  { ...ENTRY, slug: "demo-attempt-2", name: "Narrower criteria", made_by: "lee", parent: "demo-attempt-1", point: 9, checkpoint: "filter", status: "awaiting_review" },
];

/** A server with the demo family; ``role`` is the caller's role in every project. */
function serve(role: "owner" | "reviewer" | "read-only", fail?: number) {
  const posts: unknown[] = [];
  const statusOf = (slug: string): ProjectStatus => {
    const entry = FAMILY.find((p) => p.slug === slug)!;
    const parent = entry.parent ? { slug: entry.parent, point: entry.point! } : null;
    return { ...STATUS, slug, name: entry.name!, role, attempt_of: parent };
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.replace(/^\/api/, "");
      const method = init?.method ?? "GET";
      const reply = (code: number, body: unknown) => new Response(JSON.stringify(body), { status: code });
      if (path === "/projects") {
        return reply(200, { projects: ["demo-attempt-2", "other", "demo", "demo-attempt-1"], attempt_of: { "demo-attempt-1": "demo", "demo-attempt-2": "demo-attempt-1" } });
      }
      if (method === "POST" && path === "/projects/demo/attempts") {
        posts.push(JSON.parse(String(init?.body)));
        if (role === "read-only") return reply(403, { detail: "read-only" });
        if (fail) return reply(fail, { detail: "The attempt could not be made: the server said no" });
        FAMILY.push({ ...ENTRY, slug: "demo-attempt-3", name: "Other questions", made_by: "ana", parent: "demo", point: 12 });
        return reply(201, FAMILY[FAMILY.length - 1]);
      }
      const attempts = /^\/projects\/([^/]+)\/attempts$/.exec(path);
      if (attempts) return reply(200, { root: "demo", projects: FAMILY });
      const status = /^\/projects\/([^/]+)$/.exec(path);
      if (status) {
        if (status[1] === "other") return reply(200, { ...STATUS, slug: "other", name: "Other review", role });
        if (FAMILY.some((p) => p.slug === status[1])) return reply(200, statusOf(status[1]));
      }
      return reply(404, { detail: `not in this test: ${method} ${path}` });
    }),
  );
  return posts;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  FAMILY.splice(3);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function openFamily() {
  await userEvent.click(await screen.findByRole("button", { name: "Attempts" }));
  const dialog = await screen.findByRole("dialog", { name: "Attempts" });
  await within(dialog).findByRole("button", { name: "Wider queries" });
  return dialog;
}

describe("Attempts", () => {
  it.each(["owner", "reviewer"] as const)("lets a %s start an attempt with a name and a note, and opens it", async (role) => {
    window.history.replaceState(null, "", "/reviews/demo");
    const posts = serve(role);
    render(<App session={SESSION} />);
    const dialog = await openFamily();
    await userEvent.click(within(dialog).getByRole("button", { name: "Start an attempt" }));
    const form = within(dialog).getByRole("form", { name: "Start an attempt" });
    expect(within(form).getByRole("button", { name: "Start" })).toBeDisabled(); // a name is needed
    await userEvent.type(within(form).getByRole("textbox", { name: "Attempt name" }), " Other questions ");
    await userEvent.type(within(form).getByRole("textbox", { name: "Note" }), "Ask about costs");
    await userEvent.click(within(form).getByRole("button", { name: "Start" }));
    await waitFor(() => expect(window.location.pathname).toBe("/reviews/demo-attempt-3"));
    expect(posts).toEqual([{ by: "ana", name: "Other questions", note: "Ask about costs" }]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows a refused start in words and lets the person try again", async () => {
    window.history.replaceState(null, "", "/reviews/demo");
    serve("owner", 500);
    render(<App session={SESSION} />);
    const dialog = await openFamily();
    await userEvent.click(within(dialog).getByRole("button", { name: "Start an attempt" }));
    const form = within(dialog).getByRole("form", { name: "Start an attempt" });
    await userEvent.type(within(form).getByRole("textbox", { name: "Attempt name" }), "Other questions");
    await userEvent.click(within(form).getByRole("button", { name: "Start" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("the server said no");
    expect(within(form).getByRole("button", { name: "Start" })).toBeEnabled();
    expect(screen.getByRole("dialog", { name: "Attempts" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/reviews/demo");
  });

  it("shows a read-only member the family but no Start button", async () => {
    window.history.replaceState(null, "", "/reviews/demo");
    const posts = serve("read-only");
    render(<App session={SESSION} />);
    const dialog = await openFamily();
    expect(within(dialog).getByRole("button", { name: "Narrower criteria" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Start an attempt" })).not.toBeInTheDocument();
    expect(posts).toEqual([]);
  });

  it("lists the original and nested attempts with stage and maker, and opens the one chosen", async () => {
    window.history.replaceState(null, "", "/reviews/demo-attempt-1");
    serve("owner");
    render(<App session={SESSION} />);
    // the open attempt says what it is an attempt of
    expect(await screen.findByText("attempt of Demo review, from event 7", { selector: "nav *" })).toBeInTheDocument();
    const dialog = await openFamily();
    const original = within(dialog).getByRole("button", { name: "Demo review" });
    expect(original).toHaveTextContent("The original");
    const open = within(dialog).getByRole("button", { name: "Wider queries" });
    expect(open).toHaveAttribute("aria-current", "true");
    expect(open).toHaveTextContent("Made by ana, from event 7");
    expect(open).toHaveTextContent("Gather, not started");
    const nested = within(dialog).getByRole("button", { name: "Narrower criteria" });
    expect(nested).toHaveTextContent("Made by lee, from event 9");
    expect(nested).toHaveTextContent("Filter, waiting for you");
    // nested: the second attempt's list item sits inside the first attempt's
    expect(open.closest("li")).toContainElement(nested);
    expect(original.closest("li")).toContainElement(open);

    await userEvent.click(original);
    await waitFor(() => expect(window.location.pathname).toBe("/reviews/demo"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("closes on Escape and gives focus back to the button", async () => {
    window.history.replaceState(null, "", "/reviews/demo");
    serve("owner");
    render(<App session={SESSION} />);
    await openFamily();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Attempts" })).toHaveFocus();
  });

  it("puts each attempt under its original in the project list, marked as an attempt", async () => {
    serve("owner");
    render(<App session={SESSION} />);
    const list = await screen.findByRole("list");
    await within(list).findByText("attempt of Demo review, from event 7");
    const names = within(list)
      .getAllByRole("link")
      .map((b) => b.getAttribute("aria-label"));
    expect(names).toEqual(["Other review", "Demo review", "Wider queries", "Narrower criteria"]);
    expect(within(list).getByText("attempt of Wider queries, from event 9")).toBeInTheDocument();
    // each level is a step in, by one class and no inline style (#634)
    const item = (name: string) => within(list).getByRole("link", { name }).closest("li")!;
    expect(item("Demo review")).not.toHaveClass("attempt-card");
    expect(item("Wider queries")).toHaveClass("attempt-card", "depth-1");
    expect(item("Narrower criteria")).toHaveClass("attempt-card", "depth-2");
    expect(item("Narrower criteria")).not.toHaveAttribute("style");
  });

  it("names an attempt's original once, in the header by its name, not on the stage page by its id (#634)", async () => {
    window.history.replaceState(null, "", "/reviews/demo-attempt-1");
    serve("owner");
    const served = globalThis.fetch; // the stage page also needs its draft, to draw its heading
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) =>
        url.includes("/checkpoints/") ? new Response(JSON.stringify({ slug: "demo-attempt-1" }), { status: 200 }) : served(url, init),
      ),
    );
    render(<App session={SESSION} />);
    expect(await screen.findByText("attempt of Demo review, from event 7", { selector: "nav *" })).toBeInTheDocument();
    await screen.findByRole("heading", { level: 1 });
    expect(screen.getAllByText(/^attempt of /)).toHaveLength(1);
    // the header may cut the label short: its title has the words in full
    expect(screen.getByText(/^attempt of /)).toHaveAttribute("title", "attempt of Demo review, from event 7");
    expect(screen.queryByText(/attempt of demo,/)).not.toBeInTheDocument();
  });
});

describe("familyOrder", () => {
  it("puts attempts after their original, and keeps one whose original is not listed", () => {
    expect(familyOrder(["b", "a", "c", "z"], { b: "a", c: "b", z: "hidden" })).toEqual([
      { slug: "a", depth: 0 },
      { slug: "b", depth: 1 },
      { slug: "c", depth: 2 },
      { slug: "z", depth: 0 },
    ]);
  });
});
