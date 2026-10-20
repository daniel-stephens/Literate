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
    expect(await screen.findByText("Server default: OpenAI API")).toBeInTheDocument();
    expect(screen.queryByText("Fake (tests)")).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Anthropic API/ })).toBeDisabled();
    expect(screen.getByText("Not available: ANTHROPIC_API_KEY is not set")).toBeInTheDocument();
    expect(screen.getByText("Can't run here: IEEE_API_KEY is not set")).toBeInTheDocument();
    expect(screen.getByText("2 of 3 in use")).toBeInTheDocument();
    expect(screen.getByText(/of \$25\.00 spent on this review/)).toBeInTheDocument();
    expect(screen.getByText(/Only a person can approve/)).toBeInTheDocument();
  });

  it("saves the runtime and model on the server and can go back to the default", async () => {
    const puts = stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    await userEvent.click(await screen.findByRole("radio", { name: /Codex CLI/ }));
    await waitFor(() => expect(puts).toEqual([{ by: "dana", runtime: "codex", model: null, databases: null }]));
    expect(await screen.findByRole("radio", { name: /Codex CLI/ })).toBeChecked();
    expect(screen.getByLabelText("Model")).toHaveAttribute("placeholder", "gpt-5-mini");
    await userEvent.type(screen.getByLabelText("Model"), "gpt-5{Enter}");
    await waitFor(() => expect(puts.at(-1)).toEqual({ by: "dana", runtime: "codex", model: "gpt-5", databases: null }));
    await userEvent.click(await screen.findByRole("button", { name: "Use server default" }));
    await waitFor(() => expect(puts.at(-1)).toEqual({ by: "dana", runtime: null, model: null, databases: null }));
    await waitFor(() => expect(screen.getByLabelText("Model")).toHaveValue(""));
  });

  it("offers the priced models and warns about an unpriced one", async () => {
    stub(CONFIG, { runtime: "openai", model: "gpt-9", databases: null });
    const { container } = render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByLabelText("Model")).toHaveValue("gpt-9");
    const options = [...container.querySelectorAll("#priced-models option")].map((o) => o.getAttribute("value"));
    expect(options).toEqual(["gpt-4o-mini", "gpt-4.1"]);
    expect(screen.getByText(/charged at the most expensive rate \(\$20 in \/ \$120 out per 1M tokens\)/)).toBeInTheDocument();
  });

  it("knows a dated snapshot of a priced model", async () => {
    stub(CONFIG, { runtime: "openai", model: "gpt-4o-mini-2024-07-18", databases: null });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByLabelText("Model")).toHaveValue("gpt-4o-mini-2024-07-18");
    expect(screen.queryByText(/no price in the cost tracker/)).not.toBeInTheDocument();
  });

  it("says when the review's config cannot be read instead of showing the defaults", async () => {
    stub(CONFIG, undefined, { configStatus: 422 });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("config.yaml cannot be read");
    expect(screen.queryByText("Server default: OpenAI API")).not.toBeInTheDocument();
  });

  it("treats an older server without per-review config as the defaults", async () => {
    stub(CONFIG, undefined, { configStatus: 404 });
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    expect(await screen.findByRole("radio", { name: /Server default/ })).toBeChecked();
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

  it("tests the connections and shows each database's answer", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Test connections" }));
    expect(await screen.findByText("Connected (420 ms · 1,655,796 records)")).toBeInTheDocument();
    expect(screen.getByText("Failed: openalex: HTTP 503")).toBeInTheDocument();
    expect(screen.getByText("Not tested: IEEE_API_KEY is not set")).toBeInTheDocument();
  });

  it("needs the person's name to change anything", async () => {
    const puts = stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} person=" " />);
    expect(await screen.findByText(/Enter your name above/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Codex CLI/ })).toBeDisabled();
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
