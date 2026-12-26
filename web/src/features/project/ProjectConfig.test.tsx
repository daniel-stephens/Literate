import { CanWrite } from "../../access";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import DatabaseConnection from "./DatabaseConnection";
import LlmConnection from "./LlmConnection";
import ProjectConfig from "./ProjectConfig";
import type { ReviewConfig, ServerConfig } from "../../api";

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
  it("shows the budget, no Approvals panel, and no database list", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" person="dana" spent={5} />);
    expect(await screen.findByText(/of \$25\.00 spent on this review/)).toBeInTheDocument();
    expect(screen.queryByText("Approvals")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });

  it("warns when auto-approve is on and lists the server's problems", async () => {
    stub({ ...CONFIG, auto_approve: true, default_runtime: null, problems: ["LITERATE_RUNTIME='x' is not one of …"] });
    render(<ProjectConfig slug="demo" person="dana" spent={0} />);
    expect(await screen.findByText(/Auto-approve is on/)).toBeInTheDocument();
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(2);
    expect(alerts[0]).toHaveTextContent("LITERATE_RUNTIME='x'");
  });

  it("asks the server for its config once for the whole Project page (#197)", async () => {
    stub(CONFIG, { runtime: "openai", model: "gpt-4.1", databases: ["arxiv"] });
    render(
      <>
        <LlmConnection slug="demo" person="dana" />
        <DatabaseConnection slug="demo" person="dana" />
        <ProjectConfig slug="demo" person="dana" spent={2} />
      </>,
    );
    // the Configuration panel and the databases bar have drawn from the server's config; the LLM
    // bar's button is there whatever it says, so it only shows that bar is on the page
    expect(await screen.findByText(/the server's default/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Manage…" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Change…" })).toBeInTheDocument();
    const asked = vi.mocked(fetch).mock.calls.filter(([url]) => url === "/api/config");
    expect(asked).toHaveLength(1);
  });

  it("keeps Tab inside the budget dialog, and gives focus back on Escape (H14-2c2)", async () => {
    stub(CONFIG, { runtime: "openai", model: "gpt-4.1", databases: ["arxiv"] });
    render(<ProjectConfig slug="demo" person="dana" spent={2} />);
    await userEvent.click(await screen.findByRole("button", { name: "Change budget…" }));
    const dialog = screen.getByRole("dialog", { name: "Budget for this review" });
    expect(within(dialog).getByLabelText("Budget (USD)")).toHaveFocus();
    // Tab, then Shift+Tab, further than the dialog has controls: focus never leaves it (#593)
    for (const shift of [false, true]) {
      for (let press = 0; press < 20; press += 1) {
        await userEvent.tab({ shift });
        expect(dialog).toContainElement(document.activeElement as HTMLElement);
      }
    }
    // Escape closes it and gives the cursor back to the button that opened it
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change budget…" })).toHaveFocus();
  });

  it("sets the review's own budget, keeping its other choices", async () => {
    const puts = stub(CONFIG, { runtime: "openai", model: "gpt-4.1", databases: ["arxiv"] });
    render(<ProjectConfig slug="demo" person="dana" spent={2} />);
    expect(await screen.findByText(/the server's default/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change budget…" }));
    const dialog = screen.getByRole("dialog", { name: "Budget for this review" });
    const amount = within(dialog).getByLabelText("Budget (USD)");
    await userEvent.clear(amount);
    await userEvent.type(amount, "10");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(puts).toEqual([
      { by: "dana", runtime: "openai", model: "gpt-4.1", base_url: null, databases: ["arxiv"], budget_usd: 10 },
    ]);
    expect(await screen.findByText(/of \$10\.00 spent on this review/)).toBeInTheDocument();
    expect(screen.getByText(/set for this review/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("refuses an amount above the ceiling or below what was spent, and a read-only member's save", async () => {
    stub(CONFIG);
    const { rerender } = render(
      <CanWrite.Provider value={true}>
        <ProjectConfig slug="demo" person="dana" spent={3} />
      </CanWrite.Provider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Change budget…" }));
    const dialog = screen.getByRole("dialog");
    const amount = within(dialog).getByLabelText("Budget (USD)");
    const save = within(dialog).getByRole("button", { name: "Save" });
    await userEvent.clear(amount);
    await userEvent.type(amount, "30");
    expect(within(dialog).getByText("The most a review can have on this server is $25.00.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    await userEvent.clear(amount);
    await userEvent.type(amount, "1");
    expect(within(dialog).getByText("This review has already spent $3.00.")).toBeInTheDocument();
    expect(save).toBeDisabled();
    await userEvent.clear(amount);
    await userEvent.type(amount, "5");
    expect(save).toBeEnabled();
    rerender(
      <CanWrite.Provider value={false}>
        <ProjectConfig slug="demo" person="dana" spent={3} />
      </CanWrite.Provider>,
    );
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByText("Your role in this review is read-only, so you cannot change the budget.")).toBeInTheDocument();
  });

  it("goes back to the server's default, and a lowered ceiling wins", async () => {
    const puts = stub(CONFIG, { runtime: null, model: null, databases: null, budget_usd: 40 });
    render(<ProjectConfig slug="demo" person="dana" spent={0} />);
    expect(await screen.findByText(/of \$25\.00 spent on this review/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change budget…" }));
    await userEvent.click(screen.getByRole("button", { name: "Use the server's default ($25.00)" }));
    expect(puts).toEqual([{ by: "dana", runtime: null, model: null, base_url: null, databases: null, budget_usd: null }]);
    expect(await screen.findByText(/the server's default/)).toBeInTheDocument();
  });

  it("says why no budget can be set when spending already passed a lowered ceiling", async () => {
    stub(CONFIG);
    render(<ProjectConfig slug="demo" person="dana" spent={30} />);
    await userEvent.click(await screen.findByRole("button", { name: "Change budget…" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/so no new budget can be set/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Budget (USD)")).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
  });
});
