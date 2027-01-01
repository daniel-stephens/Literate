import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import type { DataUse } from "./api";
import DataUsePage from "./DataUse";
import { DATA_USE_PATH } from "./routes";
import SignIn from "./SignIn";

const FACTS: DataUse = {
  providers: [
    { runtime: "openai", host: "api.openai.com", on_this_server: false, default: true, models: ["gpt-4o-mini", "gpt-4.1"], note: null },
    { runtime: "local", host: "localhost", on_this_server: true, default: false, models: [], note: "a project's own settings may name another address" },
  ],
  stages: [
    { stage: "Screening", sends: "each paper's title and abstract, with the criteria" },
    { stage: "Chat", sends: "what you type in the chat" },
  ],
  search: { enabled: true, databases: [{ name: "openalex", host: "api.openalex.org" }] },
  storage: { files_dir: "/var/lib/literate/files", database_host: "db", backup_bucket: "org-backups" },
  policy: { written: true, text: "Unpublished drafts may go to OpenAI.", problem: null },
  feedback: "Feedback is kept in this server's database and its backups; it is not sent to a model provider.",
};

/** A server answering ``/data-use`` (with or without ``?project=``) with ``status`` and ``data``, and
 * 401 for ``/auth/me``; returns the data-use addresses asked for. */
function serve(status: number, data: unknown, me: [number, unknown] = [401, { detail: "Not logged in" }]) {
  const asked: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const answer = (code: number, body: unknown) => new Response(JSON.stringify(body), { status: code });
      if (url.startsWith("/api/data-use")) {
        asked.push(url);
        return answer(status, data);
      }
      if (url === "/api/auth/me") return answer(...me);
      if (url === "/api/projects") return answer(200, { projects: [] });
      return answer(404, { detail: "not in this test" });
    }),
  );
  return asked;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("Where your papers go", () => {
  it("shows the providers, the stages, the searches, the storage and the policy under headings", async () => {
    serve(200, FACTS);
    render(<DataUsePage />);
    expect(await screen.findByRole("heading", { level: 2, name: "Model providers" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Where your papers go" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Feedback" })).toBeInTheDocument(); // logged in
    for (const name of ["Your organisation's rules", "What each stage sends to the model provider", "Searches", "Where files are kept"]) {
      expect(screen.getByRole("heading", { level: 2, name })).toBeInTheDocument();
    }
    const providers = screen.getByRole("region", { name: "Model providers" });
    expect(within(providers).getByText("api.openai.com")).toBeInTheDocument();
    expect(providers).toHaveTextContent("(used unless a project picks another); models: gpt-4o-mini, gpt-4.1");
    expect(providers).toHaveTextContent("on this server: nothing leaves it");
    expect(screen.getByText("each paper's title and abstract, with the criteria")).toBeInTheDocument();
    const searches = screen.getByRole("region", { name: "Searches" });
    // an older server still saying searching is on: the page says what happens now (#978)
    expect(searches).toHaveTextContent("The agent drafts the queries; you run them on each database's own site");
    expect(searches).not.toHaveTextContent(/OpenAlex|Semantic Scholar|openalex/);
    expect(screen.getByText("org-backups")).toBeInTheDocument();
    expect(screen.getByText("Unpublished drafts may go to OpenAI.")).toBeInTheDocument();
    expect(screen.getByText(/Feedback is kept in this server's database and its backups/)).toBeInTheDocument();
  });

  it("says who pays for a run (#990)", async () => {
    const billing = "A review's agents run on the model connection its owner chose for it, with that owner's key.";
    serve(200, { ...FACTS, billing });
    render(<DataUsePage />);
    expect(await screen.findByText(billing)).toBeInTheDocument();
  });

  it("says plainly when the policy is not written, searching is off and nothing is backed up", async () => {
    const unwritten = "Your organisation's policy on sending unpublished material to a model provider has not been written yet.";
    serve(200, {
      ...FACTS,
      providers: [],
      search: { enabled: false, databases: [] },
      storage: { ...FACTS.storage, backup_bucket: null },
      policy: { written: false, text: unwritten, problem: "LITERATE_DATA_POLICY names /x, which cannot be read" },
    });
    render(<DataUsePage />);
    expect(await screen.findByText(unwritten)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("cannot be read");
    expect(screen.getByText(/No model provider is set up on this server/)).toBeInTheDocument();
    expect(screen.getByText(/Literate itself sends no query or paper identifier to a database/)).toBeInTheDocument();
    expect(screen.getByText(/No S3 backup bucket/)).toBeInTheDocument();
  });

  it("asks for a log-in without a session, with a link back to the log-in page", async () => {
    serve(401, { detail: "Not logged in" });
    render(<DataUsePage />);
    expect(await screen.findByText(/Log in to read this page/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Log in" })).toHaveAttribute("href", "/");
    expect(screen.queryByRole("heading", { level: 2 })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Feedback" })).not.toBeInTheDocument();
  });

  it("is reached by keyboard from the log-in page", async () => {
    serve(401, { detail: "Not logged in" });
    render(<SignIn>{() => null}</SignIn>);
    const link = await screen.findByRole("link", { name: "Where your papers go" });
    expect(link).toHaveAttribute("href", DATA_USE_PATH);
    const user = userEvent.setup();
    for (let i = 0; i < 4 && document.activeElement !== link; i += 1) await user.tab();
    expect(link).toHaveFocus();
  });

  it("is reached by keyboard from the app's header, and the page's own links too", async () => {
    serve(200, FACTS, [200, { username: "dana", admin: false }]);
    render(<SignIn>{(session) => <App session={session} />}</SignIn>);
    const link = await screen.findByRole("link", { name: "Where your papers go" });
    expect(link.closest("header")).not.toBeNull();
    const user = userEvent.setup();
    for (let i = 0; i < 6 && document.activeElement !== link; i += 1) await user.tab();
    expect(link).toHaveFocus();
  });

  it("puts its back link first in the keyboard order", async () => {
    serve(200, FACTS);
    render(<DataUsePage />);
    await screen.findByRole("heading", { level: 2, name: "Model providers" });
    await userEvent.setup().tab();
    expect(screen.getByRole("link", { name: "Back to Literate" })).toHaveFocus();
  });

  it("asks for the open project's connections, and names a connection a check used", async () => {
    window.history.replaceState(null, "", `${DATA_USE_PATH}?project=demo`);
    const checked = {
      runtime: "openai",
      host: "api.openai.com",
      on_this_server: false,
      default: false,
      models: ["gpt-4.1"],
      note: "a model check on this project sent titles and abstracts here",
      connection: "Lab OpenAI",
    };
    const asked = serve(200, { ...FACTS, providers: [...FACTS.providers, checked] });
    render(<DataUsePage />);
    const providers = await screen.findByRole("region", { name: "Model providers" });
    expect(asked).toEqual(["/api/data-use?project=demo"]);
    expect(providers).toHaveTextContent("through the model connection “Lab OpenAI”; models: gpt-4.1. Note: a model check on this project sent");
  });

  it("links from the header with the open project", async () => {
    window.location.hash = "demo";
    serve(200, FACTS, [200, { username: "dana", admin: false }]);
    render(<SignIn>{(session) => <App session={session} />}</SignIn>);
    const link = await screen.findByRole("link", { name: "Where your papers go" });
    expect(link).toHaveAttribute("href", `${DATA_USE_PATH}?project=demo`);
  });
});
