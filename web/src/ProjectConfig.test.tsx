import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProjectConfig from "./ProjectConfig";
import { loadChoice } from "./agentChoice";
import { api, type ServerConfig } from "./api";

const CONFIG: ServerConfig = {
  runtimes: [
    { name: "openai", default_model: "gpt-4o-mini", model_env: "LITERATE_OPENAI_MODEL", ready: true, reason: null },
    { name: "anthropic", default_model: "claude-haiku-4-5", model_env: "LITERATE_ANTHROPIC_MODEL", ready: false, reason: "ANTHROPIC_API_KEY is not set" },
    { name: "codex", default_model: "gpt-5-mini", model_env: null, ready: true, reason: null },
    { name: "fake", default_model: null, model_env: null, ready: true, reason: null },
  ],
  default_runtime: "openai",
  runtime_env: "LITERATE_RUNTIME",
  budget_usd: 25,
  budget_env: "LITERATE_BUDGET_USD",
  auto_approve: false,
  connectors: [
    { name: "arxiv", ready: true, reason: null },
    { name: "ieee", ready: false, reason: "IEEE_API_KEY is not set" },
  ],
  problems: [],
};

function stub(config: ServerConfig) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/config") return new Response(JSON.stringify(config), { status: 200 });
    return new Response(JSON.stringify({ job_id: "j", ...JSON.parse(String(init?.body ?? "{}")) }), { status: 202 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("ProjectConfig", () => {
  it("shows what the server can run, with the reason for what it cannot", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={5} />);
    expect(await screen.findByText("Server default: OpenAI API")).toBeInTheDocument();
    expect(screen.queryByText("Fake (tests)")).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Anthropic API/ })).toBeDisabled();
    expect(screen.getByText("Not available: ANTHROPIC_API_KEY is not set")).toBeInTheDocument();
    expect(screen.getByText("Skipped: IEEE_API_KEY is not set")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 ready")).toBeInTheDocument();
    expect(screen.getByText(/of \$25\.00 spent on this review/)).toBeInTheDocument();
    expect(screen.getByText(/Only a person can approve/)).toBeInTheDocument();
  });

  it("saves the runtime and model for this review and can go back to the default", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" spent={0} />);
    await userEvent.click(await screen.findByRole("radio", { name: /Codex CLI/ }));
    expect(loadChoice("demo")).toEqual({ runtime: "codex", model: "" });
    expect(screen.getByLabelText("Model")).toHaveAttribute("placeholder", "gpt-5-mini");
    await userEvent.type(screen.getByLabelText("Model"), "gpt-5{Enter}");
    expect(loadChoice("demo")).toEqual({ runtime: "codex", model: "gpt-5" });
    expect(loadChoice("other")).toEqual({ runtime: "", model: "" });
    await userEvent.click(screen.getByRole("button", { name: "Use server default" }));
    expect(loadChoice("demo")).toEqual({ runtime: "", model: "" });
    expect(screen.getByLabelText("Model")).toHaveValue("");
  });

  it("warns when auto-approve is on and lists the server's problems", async () => {
    stub({ ...CONFIG, auto_approve: true, default_runtime: null, problems: ["LITERATE_RUNTIME='x' is not one of …"] });
    render(<ProjectConfig slug="demo" spent={0} />);
    expect(await screen.findByText(/Auto-approve is on/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("LITERATE_RUNTIME='x'");
  });
});

describe("api with an agent choice", () => {
  it("sends the runtime and model only when they are set", async () => {
    const fetchMock = stub(CONFIG);
    await api.runScoping("demo", "books", { runtime: "codex", model: " gpt-5 " });
    await api.runScoping("demo", "books", { runtime: "", model: "" });
    const bodies = fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toEqual([{ request: "books", runtime: "codex", model: "gpt-5" }, { request: "books" }]);
  });
});
