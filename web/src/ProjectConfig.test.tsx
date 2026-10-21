import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ProjectConfig from "./ProjectConfig";
import { api, type ReviewConfig, type ServerConfig } from "./api";

const CONFIG: ServerConfig = {
  runtimes: [
    {
      name: "openai",
      default_model: "gpt-4o-mini",
      model_env: "LITERATE_OPENAI_MODEL",
      ready: true,
      reason: null,
      models: [
        { id: "gpt-4o-mini", input_usd: 0.15, output_usd: 0.6 },
        { id: "gpt-4.1", input_usd: 2, output_usd: 8 },
      ],
    },
    { name: "anthropic", default_model: "claude-haiku-4-5", model_env: "LITERATE_ANTHROPIC_MODEL", ready: false, reason: "ANTHROPIC_API_KEY is not set" },
    { name: "codex", default_model: "gpt-5-mini", model_env: null, ready: true, reason: null },
    { name: "fake", default_model: null, model_env: null, ready: true, reason: null },
  ],
  default_runtime: "openai",
  runtime_env: "LITERATE_RUNTIME",
  budget_usd: 25,
  budget_env: "LITERATE_BUDGET_USD",
  fallback_price: { input_usd: 20, output_usd: 120 },
  auto_approve: false,
  connectors: [
    { name: "arxiv", ready: true, reason: null },
    { name: "openalex", ready: true, reason: null },
    { name: "ieee", ready: false, reason: "IEEE_API_KEY is not set" },
  ],
  problems: [],
};

/** A server with a review config that PUT replaces; returns the bodies sent. */
function stub(
  server: ServerConfig,
  review: ReviewConfig = { runtime: null, model: null, databases: null },
  options: { configStatus?: number; hold?: Promise<void> } = {},
) {
  let saved = review;
  const puts: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
      if (url === "/api/config") return json(server);
      if (url === "/api/projects/demo/config" && init?.method === "PUT") {
        const { by, ...rest } = JSON.parse(String(init.body)) as ReviewConfig & { by: string };
        puts.push({ by, ...rest });
        await options.hold;
        saved = rest;
        return json(saved);
      }
      if (url === "/api/projects/demo/config") {
        return options.configStatus ? json({ detail: "config.yaml cannot be read: bad" }, options.configStatus) : json(saved);
      }
      if (url === "/api/config/connectors/check") {
        const asked = JSON.parse(String(init?.body ?? "{}")).names as string[] | undefined;
        if (asked) return json({ connectors: [{ name: asked[0], status: "ok", reason: null, total: 7, ms: 50 }] });
        return json({
          connectors: [
            { name: "arxiv", status: "ok", reason: null, total: 1655796, ms: 420 },
            { name: "openalex", status: "failed", reason: "openalex: HTTP 503", total: null, ms: 900 },
            { name: "ieee", status: "skipped", reason: "IEEE_API_KEY is not set", total: null, ms: 0 },
          ],
        });
      }
      return json({ detail: "not found" }, 404);
    }),
  );
  return puts;
}

afterEach(() => vi.unstubAllGlobals());

describe("ProjectConfig", () => {
  it("shows what the server can run, with the reason for what it cannot", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={5} person="dana" />);
    expect(await screen.findByText("Can't run here: IEEE_API_KEY is not set")).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument(); // the LLM is chosen in its own modal
    expect(screen.getByText("2 of 3 in use")).toBeInTheDocument();
    expect(screen.getByText(/of \$25\.00 spent on this review/)).toBeInTheDocument();
    expect(screen.getByText(/Only a person can approve/)).toBeInTheDocument();
  });

  it("says when the review's config cannot be read instead of showing the defaults", async () => {
    stub(CONFIG, undefined, { configStatus: 422 });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("config.yaml cannot be read");
    expect(screen.queryByText("Databases")).not.toBeInTheDocument();
  });

  it("treats an older server without per-review config as the defaults", async () => {
    stub(CONFIG, undefined, { configStatus: 404 });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByRole("checkbox", { name: "Use OpenAlex" })).toBeChecked();
  });

  it("saves one change at a time", async () => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => (release = resolve));
    const puts = stub(CONFIG, undefined, { hold });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Use OpenAlex" }));
    expect(screen.getByRole("checkbox", { name: "Use arXiv" })).toBeDisabled(); // while saving
    release();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Use arXiv" })).toBeEnabled());
    expect(puts).toHaveLength(1);
  });

  it("turns databases off and on for this review", async () => {
    const puts = stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    const openalex = await screen.findByRole("checkbox", { name: "Use OpenAlex" });
    expect(openalex).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Use IEEE Xplore" })).toBeDisabled();
    await userEvent.click(openalex);
    await waitFor(() => expect(puts.at(-1)).toEqual({ by: "dana", runtime: null, model: null, databases: ["arxiv"] }));
    expect(await screen.findByText("1 of 3 in use")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use every ready database" }));
    await waitFor(() => expect(puts.at(-1)).toEqual({ by: "dana", runtime: null, model: null, databases: null }));
  });

  it("tests all the databases from the status line, or one on its own", async () => {
    stub(CONFIG);
    const fetchMock = vi.mocked(fetch);
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByText("Connections not tested yet")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Test all" }));
    expect(await screen.findByText("Connected (420 ms · 1,655,796 records)")).toBeInTheDocument();
    expect(screen.getByText("Failed: openalex: HTTP 503")).toBeInTheDocument();
    expect(screen.getByText("Not tested: IEEE_API_KEY is not set")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 databases in use connected")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Test arXiv" }));
    await waitFor(() => expect(screen.getByText(/Last tested/)).toBeInTheDocument());
    expect(screen.getByText("Failed: openalex: HTTP 503")).toBeInTheDocument(); // the earlier answer stays
    const bodies = fetchMock.mock.calls
      .filter(([url]) => url === "/api/config/connectors/check")
      .map(([, init]) => JSON.parse(String((init as RequestInit).body)));
    expect(bodies).toEqual([{}, { names: ["arxiv"] }]);
  });

  it("counts only tested databases when some are not tested yet", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Test arXiv" }));
    expect(await screen.findByText("1 of 1 tested connected · 1 not tested yet")).toBeInTheDocument();
  });

  it("tests without a name; changing what is used needs one", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person="" />);
    expect(await screen.findByRole("button", { name: "Test all" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Test arXiv" })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: "Use arXiv" })).toBeDisabled();
  });
  it("needs the person's name to change anything", async () => {
    const puts = stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person=" " />);
    expect(await screen.findByText(/Enter your name above/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Use OpenAlex" })).toBeDisabled();
    expect(puts).toEqual([]);
  });

  it("warns when auto-approve is on and lists the server's problems", async () => {
    stub({ ...CONFIG, auto_approve: true, default_runtime: null, problems: ["LITERATE_RUNTIME='x' is not one of …"] });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByText(/Auto-approve is on/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("LITERATE_RUNTIME='x'");
  });
});

describe("api", () => {
  it("sends no runtime or model with scoping and chat: the server reads the review config", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ job_id: "j" }), { status: 202 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.runScoping("demo", "books");
    await api.chat("demo", "hi");
    const bodies = fetchMock.mock.calls.map((call) => JSON.parse(String((call as unknown[])[1] && ((call as unknown[])[1] as RequestInit).body)));
    expect(bodies).toEqual([{ request: "books" }, { text: "hi" }]);
  });
});
