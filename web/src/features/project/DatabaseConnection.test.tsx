import { CanWrite } from "../../access";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import DatabaseConnection from "./DatabaseConnection";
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

describe("DatabaseConnection", () => {
  it("is one status bar, not a list, until Manage is opened", async () => {
    stub(CONFIG);
    render(<DatabaseConnection slug="demo" person="dana" />);
    expect(await screen.findByText("Databases: 2 in use, not tested yet")).toBeInTheDocument();
    expect(screen.getByText("arXiv, OpenAlex")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog", { name: "Databases" });
    expect(within(dialog).getByRole("checkbox", { name: "Use OpenAlex" })).toBeChecked();
    expect(within(dialog).getByRole("checkbox", { name: "Use IEEE Xplore" })).toBeDisabled();
    expect(within(dialog).getByText("Can't run here: IEEE_API_KEY is not set")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("tests all from the bar and says how many answered", async () => {
    stub(CONFIG);
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Test all" }));
    expect(await screen.findByText("Databases: 1 of 2 in use connected")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Connected (420 ms · 1,655,796 records)")).toBeInTheDocument();
    expect(within(dialog).getByText("Failed: openalex: HTTP 503")).toBeInTheDocument();
    // the full reason is on hover too, since a long one is clamped to three lines
    expect(within(dialog).getByText("Failed: openalex: HTTP 503")).toHaveAttribute("title", "Failed: openalex: HTTP 503");
    expect(within(dialog).getByText("Not tested: IEEE_API_KEY is not set")).toHaveAttribute(
      "title",
      "Not tested: IEEE_API_KEY is not set",
    );
  });

  it("keeps Tab inside the databases dialog, and gives focus back on Escape (H14-2c2)", async () => {
    stub(CONFIG);
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog", { name: "Databases" });
    expect(within(dialog).getByRole("button", { name: "Done" })).toHaveFocus();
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
    expect(screen.getByRole("button", { name: "Manage…" })).toHaveFocus();
  });

  it("tests one database from the modal and keeps the others' answers", async () => {
    stub(CONFIG);
    const fetchMock = vi.mocked(fetch);
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Test all" }));
    await screen.findByText("Databases: 1 of 2 in use connected");
    await userEvent.click(screen.getByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test arXiv" }));
    expect(await within(dialog).findByText("Connected (50 ms · 7 records)")).toBeInTheDocument();
    expect(within(dialog).getByText("Failed: openalex: HTTP 503")).toBeInTheDocument();
    const bodies = fetchMock.mock.calls
      .filter(([url]) => url === "/api/config/connectors/check")
      .map(([, init]) => JSON.parse(String((init as RequestInit).body)));
    expect(bodies).toEqual([{}, { names: ["arxiv"] }]);
  });

  it("runs one check at a time", async () => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => (release = resolve));
    stub(CONFIG);
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (url === "/api/config/connectors/check") await hold;
      return base(url as string, init);
    });
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test arXiv" }));
    expect(within(dialog).getByRole("button", { name: "Test OpenAlex" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Testing…" })).toBeDisabled(); // Test all
    release();
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Test OpenAlex" })).toBeEnabled());
  });

  it("counts only tested databases when some are not tested yet", async () => {
    stub(CONFIG);
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Test arXiv" }));
    expect(await screen.findByText("Databases: 1 of 1 tested connected · 1 not tested yet")).toBeInTheDocument();
  });

  it("turns databases off and on for this review, one save at a time", async () => {
    let release = () => {};
    const hold = new Promise<void>((resolve) => (release = resolve));
    const puts = stub(CONFIG, undefined, { hold });
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Use OpenAlex" }));
    expect(within(dialog).getByRole("checkbox", { name: "Use arXiv" })).toBeDisabled(); // while saving
    release();
    await waitFor(() => expect(puts).toEqual([{ by: "dana", runtime: null, model: null, base_url: null, databases: ["arxiv"], budget_usd: null }]));
    expect(await screen.findByText("Databases: 1 in use, not tested yet")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Use every ready database" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ databases: null }));
  });

  it("lets a read-only member test the connection but not change what is used", async () => {
    stub(CONFIG);
    render(<CanWrite.Provider value={false}><DatabaseConnection slug="demo" person="dana" /></CanWrite.Provider>);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/read-only, so you cannot change which databases are used/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Test arXiv" })).toBeEnabled();
    expect(within(dialog).getByRole("checkbox", { name: "Use arXiv" })).toBeDisabled();
  });

  it("keeps focus where it is while a choice is saved", async () => {
    stub(CONFIG);
    render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    const box = within(screen.getByRole("dialog")).getByRole("checkbox", { name: "Use OpenAlex" });
    box.focus();
    await userEvent.keyboard(" ");
    await waitFor(() => expect(box).not.toBeChecked());
    await waitFor(() => expect(box).toBeEnabled());
    expect(box).toHaveFocus();
  });

  it("closes on the backdrop", async () => {
    stub(CONFIG);
    const { container } = render(<DatabaseConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Manage…" }));
    await userEvent.click(container.querySelector(".modal-backdrop")!);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("treats an older server without per-review config as the defaults", async () => {
    stub(CONFIG, undefined, { configStatus: 404 });
    render(<DatabaseConnection slug="demo" person="dana" />);
    expect(await screen.findByText("Databases: 2 in use, not tested yet")).toBeInTheDocument();
  });

  it("says when the review's config cannot be read", async () => {
    stub(CONFIG, undefined, { configStatus: 422 });
    render(<DatabaseConnection slug="demo" person="dana" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("config.yaml cannot be read");
  });
});
