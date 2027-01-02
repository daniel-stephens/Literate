import { CanWrite, OWN_MODEL_NEEDED, OWNER_MUST_CHOOSE } from "../../access";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import LlmConnection, { LlmPill } from "./LlmConnection";
import { forgetConnections, forgetTests, keepConnection } from "./ModelConnections";
import { api, type LlmCheck, type ModelConnection, type ReviewConfig, type ServerConfig } from "../../api";
import { clearLlmChecks } from "./llmStatus";

const SERVER: ServerConfig = {
  runtimes: [
    { name: "openai", default_model: "gpt-4o-mini", model_env: "LITERATE_OPENAI_MODEL", ready: true, reason: null, models: [{ id: "gpt-4o-mini", input_usd: 0.15, output_usd: 0.6 }, { id: "gpt-4.1", input_usd: 2, output_usd: 8 }] },
    { name: "anthropic", default_model: "claude-haiku-4-5", model_env: "LITERATE_ANTHROPIC_MODEL", ready: false, reason: "ANTHROPIC_API_KEY is not set" },
    { name: "local", default_model: null, model_env: "LITERATE_LOCAL_MODEL", ready: true, reason: null, base_url: "http://localhost:11434/v1" },
  ],
  default_runtime: "openai",
  runtime_env: "LITERATE_RUNTIME",
  budget_usd: 25,
  budget_env: "LITERATE_BUDGET_USD",
  fallback_price: { input_usd: 20, output_usd: 120 },
  auto_approve: false,
  problems: [],
};

const MINE: ModelConnection[] = [
  { id: 7, name: "Lab server", kind: "openai-compatible", model: "llama3.1", base_url: "https://models.example.org/v1", host: "models.example.org", has_key: false, key_last4: null, price_in: null, price_out: null, free: true },
];

function answer(overrides: Partial<LlmCheck> = {}): LlmCheck {
  return { runtime: "openai", active: true, reason: null, model: null, model_listed: null, models: ["gpt-4o-mini"], base_url: null, ms: 120, ...overrides };
}

/** A server whose LLM check answers with ``check(body)``; returns the bodies sent. */
function stub(
  review: ReviewConfig,
  check: (body: { runtime: string | null; model: string | null; base_url: string | null }) => LlmCheck,
  server: ServerConfig = SERVER,
  own: {
    mine?: ModelConnection[];
    connectionCheck?: (id: number) => LlmCheck;
    listFor?: (id: number) => { active: boolean; reason: string | null; models: string[] };
  } = {},
) {
  let saved = review;
  let mine = own.mine ?? MINE;
  const checks: unknown[] = [];
  const puts: unknown[] = [];
  const added: unknown[] = [];
  const connectionChecks: number[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (url === "/api/config") return json(server);
      if (url === "/api/config/llm/check") {
        checks.push(body);
        return json(check(body));
      }
      if (url === "/api/projects/demo/config" && init?.method === "PUT") {
        puts.push(body);
        const rest: ReviewConfig = { ...(body as ReviewConfig & { by?: string }) };
        delete (rest as { by?: string }).by;
        saved = rest;
        return json(saved);
      }
      if (url === "/api/projects/demo/config") return json(saved);
      if (url === "/api/connections" && init?.method === "POST") {
        added.push(body);
        const made: ModelConnection = { ...MINE[0], ...(body as Partial<ModelConnection>), id: 9, host: "api.openai.com", has_key: true, key_last4: "abcd", base_url: null, free: false };
        mine = [...mine, made];
        return new Response(JSON.stringify(made), { status: 201 });
      }
      if (url === "/api/connections") return json(mine);
      if (url === "/api/connections/models") {
        const id = Number((body as { connection_id?: number }).connection_id);
        return json(own.listFor?.(id) ?? { active: true, reason: null, models: ["llama3.1", "qwen2.5"] });
      }
      const edited = /^\/api\/connections\/(\d+)$/.exec(url);
      if (edited && init?.method === "PUT") {
        added.push(body);
        const row = { ...mine.find((c) => c.id === Number(edited[1]))!, ...(body as Partial<ModelConnection>) };
        mine = [...mine.filter((c) => c.id !== row.id), row];
        return json(row);
      }
      const checked = /^\/api\/connections\/(\d+)\/check$/.exec(url);
      if (checked && own.connectionCheck) {
        connectionChecks.push(Number(checked[1]));
        return json(own.connectionCheck(Number(checked[1])));
      }
      return new Response(JSON.stringify({ detail: "no" }), { status: 404 });
    }),
  );
  return { checks, puts, added, connectionChecks };
}

afterEach(() => {
  forgetTests();
  forgetConnections();
  vi.unstubAllGlobals();
  clearLlmChecks();
});

const DEFAULT_CONFIG: ReviewConfig = { runtime: null, model: null, base_url: null, databases: ["arxiv"] };

describe("LlmConnection", () => {
  it("checks the review's connection and says it is active", async () => {
    const { checks } = stub(DEFAULT_CONFIG, () => answer());
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Active")).toBeInTheDocument();
    expect(screen.getByText(/OpenAI API \(server default\) · gpt-4o-mini/)).toBeInTheDocument();
    expect(checks).toEqual([{ runtime: null, model: null, base_url: null }]);
    expect(screen.queryByRole("list")).not.toBeInTheDocument(); // a status, not a list of runtimes
  });

  it("says why it is not connected, and tests again on request", async () => {
    let calls = 0;
    const { checks } = stub(DEFAULT_CONFIG, () => {
      calls += 1;
      return calls === 1 ? answer({ active: false, reason: "OPENAI_API_KEY is not set", models: [] }) : answer();
    });
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Not connected")).toBeInTheDocument();
    expect(screen.getByText(/OPENAI_API_KEY is not set/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Test" }));
    expect(await screen.findByText("LLM connection: Active")).toBeInTheDocument();
    expect(checks).toHaveLength(2);
  });

  it("keeps Tab inside the LLM connection dialog, and gives focus back on Escape (H14-2c2)", async () => {
    stub(DEFAULT_CONFIG, () => answer());
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog", { name: "LLM connection" });
    expect(within(dialog).getByRole("combobox", { name: /Provider/ })).toHaveFocus();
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
    expect(screen.getByRole("button", { name: "Change…" })).toHaveFocus();
  });

  it("connects a local LLM from the modal: address, test, model from the list, save", async () => {
    const { checks, puts } = stub(DEFAULT_CONFIG, (body) =>
      body.runtime === "local"
        ? answer({ runtime: "local", models: ["llama3.1:8b", "qwen2.5:7b"], base_url: body.base_url, model: body.model, model_listed: body.model ? true : null })
        : answer(),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog", { name: "LLM connection" });
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: /Provider/ }), "local");
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Server address/ }), "http://localhost:1234/v1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    expect(await within(dialog).findByText(/Connected in 120 ms · 2 models listed/)).toBeInTheDocument();
    expect(checks.slice(-2)).toEqual([
      { runtime: "local", model: null, base_url: "http://localhost:1234/v1" },
      { runtime: "local", model: "llama3.1:8b", base_url: "http://localhost:1234/v1" }, // the picked model
    ]);
    const model = within(dialog).getByRole("combobox", { name: "Model" });
    expect(model).toHaveValue("llama3.1:8b"); // the first listed model is picked
    const suggestions = [...document.querySelectorAll("#llm-model-options option")].map((o) => o.getAttribute("value"));
    expect(suggestions).toEqual(["llama3.1:8b", "qwen2.5:7b"]);
    fireEvent.change(model, { target: { value: "qwen2.5:7b" } }); // a suggestion picked: tested at once
    await waitFor(() => expect(checks.at(-1)).toEqual({ runtime: "local", model: "qwen2.5:7b", base_url: "http://localhost:1234/v1" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(puts).toEqual([
        { by: "dana", runtime: "local", model: "qwen2.5:7b", base_url: "http://localhost:1234/v1", databases: ["arxiv"], budget_usd: null, connection: null },
      ]),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await screen.findByText(/Local LLM · qwen2\.5:7b · http:\/\/localhost:1234\/v1/)).toBeInTheDocument();
  });

  it("says the check failed when the server cannot be asked", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/config/llm/check") return new Response(JSON.stringify({ detail: "boom" }), { status: 500 });
        if (url === "/api/projects/demo/config") return new Response(JSON.stringify(DEFAULT_CONFIG), { status: 200 });
        return new Response(JSON.stringify(SERVER), { status: 200 });
      }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Check failed")).toBeInTheDocument();
  });

  it("says the check failed when a check that passed is run again and cannot be asked (#191)", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
        if (url === "/api/config/llm/check") {
          calls += 1;
          return calls === 1 ? json(answer()) : json({ detail: "boom" }, 500);
        }
        if (url === "/api/projects/demo/config") return json(DEFAULT_CONFIG);
        return json(SERVER);
      }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Active")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Test" }));
    // the older success is dropped: the bar does not go on saying Active
    expect(await screen.findByText("LLM connection: Check failed")).toBeInTheDocument();
    expect(screen.queryByText("LLM connection: Active")).not.toBeInTheDocument();
    expect(calls).toBe(2);
  });

  it("drops a failed test's message when the address changes (#191)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
        if (url === "/api/config") return json(SERVER);
        if (url === "/api/projects/demo/config") return json({ ...DEFAULT_CONFIG, runtime: "local", model: "a" });
        if (JSON.parse(String(init?.body)).base_url === null) return json(answer({ runtime: "local", model: "a" }));
        return json({ detail: "the old address did not answer" }, 500);
      }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    const address = within(dialog).getByRole("textbox", { name: /Server address/ });
    await userEvent.type(address, "http://old:1/v1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("the old address did not answer");
    await userEvent.type(address, "2"); // another address: the failure was not about this one
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows only the newest test when models are picked quickly", async () => {
    const pending: ((value: LlmCheck) => void)[] = [];
    let checks = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });
        if (url === "/api/config") return json(SERVER);
        if (url === "/api/projects/demo/config") return json({ ...DEFAULT_CONFIG, runtime: "local", model: "aa" });
        checks += 1;
        if (checks === 1) return json(answer({ runtime: "local", model: "a", models: ["aa", "bb"], tools: true })); // the bar
        return new Promise<Response>((resolve) => pending.push((value) => resolve(json(value))));
      }),
    );
    const done = (model: string, tools: boolean) => answer({ runtime: "local", model, models: ["aa", "bb"], tools });
    render(<LlmConnection slug="demo" person="dana" />);
    await screen.findByText("LLM connection: Active");
    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    await waitFor(() => expect(pending).toHaveLength(1));
    pending[0](done("aa", true));
    const model = await within(dialog).findByRole("combobox", { name: "Model" });
    await within(dialog).findByText(/2 models listed/);
    fireEvent.change(model, { target: { value: "" } });
    fireEvent.change(model, { target: { value: "bb" } }); // picks "bb": tests it
    fireEvent.change(model, { target: { value: "" } });
    fireEvent.change(model, { target: { value: "aa" } }); // then "aa", before "bb" answers
    await waitFor(() => expect(pending).toHaveLength(3));
    pending[2](done("aa", true));
    pending[1](done("bb", false)); // the stale answer arrives last
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Test connection" })).toBeEnabled());
    expect(within(dialog).queryByText(/cannot call tools/)).not.toBeInTheDocument();
  });

  it("drops a test still running when the address changes", async () => {
    const pending: ((value: LlmCheck) => void)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200 });
        if (url === "/api/config") return json(SERVER);
        if (url === "/api/projects/demo/config") return json({ ...DEFAULT_CONFIG, runtime: "local", model: "a" });
        if (JSON.parse(String(init?.body)).base_url === null) return json(answer({ runtime: "local", model: "a" }));
        return new Promise<Response>((resolve) => pending.push((value) => resolve(json(value))));
      }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    const address = within(dialog).getByRole("textbox", { name: /Server address/ });
    await userEvent.type(address, "http://old:1/v1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    await waitFor(() => expect(pending).toHaveLength(1));
    await userEvent.type(address, "2"); // the address changes while the old test runs
    pending[0](answer({ runtime: "local", model: "a", models: ["a"] }));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Test connection" })).toBeEnabled());
    expect(within(dialog).queryByText(/Connected in/)).not.toBeInTheDocument();
    expect(within(dialog).getByText("Test the connection before saving.")).toBeInTheDocument();
  });

  it("does not test while a name is being typed, and offers only the server's models", async () => {
    const { checks } = stub(DEFAULT_CONFIG, (body) =>
      answer({ runtime: body.runtime, model: body.model, models: ["llama3.1", "llama3.1:8b"], tools: true }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: /Provider/ }), "local");
    expect(within(dialog).queryByText(/pick one of the suggestions/)).not.toBeInTheDocument(); // none yet
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    await within(dialog).findByText(/2 models listed/);
    const before = checks.length;
    const model = within(dialog).getByRole("combobox", { name: "Model" });
    await userEvent.clear(model);
    await userEvent.type(model, "llama3.1:8b"); // passes through "llama3.1" while typing
    expect(checks.length).toBe(before); // no test mid-typing
    const suggestions = [...document.querySelectorAll("#llm-model-options option")].map((o) => o.getAttribute("value"));
    expect(suggestions).toEqual(["llama3.1", "llama3.1:8b"]); // never the typed text itself
    await userEvent.tab();
    await waitFor(() => expect(checks.length).toBe(before + 1));
  });

  it("tests the same model again after the address changes", async () => {
    const { checks } = stub(DEFAULT_CONFIG, (body) => answer({ runtime: body.runtime, model: body.model, models: ["llama3.1"], tools: true }));
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: /Provider/ }), "local");
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    await within(dialog).findByText(/models listed/); // auto-picked llama3.1 and tested it
    const before = checks.length;
    await userEvent.click(within(dialog).getByRole("combobox", { name: "Model" }));
    await userEvent.tab(); // leaving it unchanged: already tested, no second test
    expect(checks.length).toBe(before);
    await userEvent.type(within(dialog).getByRole("textbox", { name: /Server address/ }), "http://other:1/v1");
    await userEvent.click(within(dialog).getByRole("combobox", { name: "Model" }));
    await userEvent.tab(); // a new address: the same model is tested there
    await waitFor(() => expect(checks.at(-1)).toEqual({ runtime: "local", model: "llama3.1", base_url: "http://other:1/v1" }));
  });

  it("saves a model name typed by hand", async () => {
    const { checks, puts } = stub(DEFAULT_CONFIG, (body) =>
      answer({ runtime: body.runtime, model: body.model, models: ["llama3.1"], model_listed: body.model === "llama3.1", tools: true }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: /Provider/ }), "local");
    await userEvent.type(within(dialog).getByRole("combobox", { name: "Model" }), "my-finetune:q4");
    await userEvent.tab(); // leaving the field tests the typed model
    await waitFor(() => expect(checks.at(-1)).toEqual({ runtime: "local", model: "my-finetune:q4", base_url: null }));
    expect(await within(dialog).findByText(/my-finetune:q4 is not one of them/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ runtime: "local", model: "my-finetune:q4" }));
  });

  it("warns when the provider does not list the chosen model", async () => {
    stub({ ...DEFAULT_CONFIG, runtime: "local", model: "gpt-oss" }, () =>
      answer({ runtime: "local", model: "gpt-oss", model_listed: false, models: ["llama3.1"] }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Connected, model not found")).toBeInTheDocument();
    expect(screen.getByText(/does not list gpt-oss/)).toBeInTheDocument();
  });

  it("warns when a local model cannot call tools", async () => {
    stub({ ...DEFAULT_CONFIG, runtime: "local", model: "gemma3:4b" }, () =>
      answer({ runtime: "local", model: "gemma3:4b", model_listed: true, models: ["gemma3:4b"], tools: false }),
    );
    render(<LlmConnection slug="demo" person="dana" />);
    expect(await screen.findByText("LLM connection: Connected, model cannot call tools")).toBeInTheDocument();
    expect(screen.getByText(/cannot call tools, which every Literate agent needs/)).toBeInTheDocument();
  });

  it("warns about an unpriced cloud model and offers the priced ones", async () => {
    stub(DEFAULT_CONFIG, () => answer());
    render(<LlmConnection slug="demo" person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: /Provider/ }), "openai");
    const model = within(dialog).getByRole("combobox", { name: "Model" });
    const suggestions = [...document.querySelectorAll("#llm-model-options option")].map((o) => o.getAttribute("value"));
    expect(suggestions).toEqual(["gpt-4o-mini", "gpt-4.1"]);
    await userEvent.type(model, "gpt-9"); // any name can be typed
    expect(within(dialog).getByText(/charged at the most expensive rate \(\$20 in \/ \$120 out/)).toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: /Anthropic API \(not available here\)/ })).toBeInTheDocument();
  });

  it("closes the modal on Escape, and offers a read-only member no save", async () => {
    stub(DEFAULT_CONFIG, () => answer());
    render(<CanWrite.Provider value={false}><LlmConnection slug="demo" person="dana" /></CanWrite.Provider>);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("LlmConnection: a named model connection (H13-6c)", () => {
  it("lets an owner name one of their connections for the review, and clear it", async () => {
    const { puts } = stub(DEFAULT_CONFIG, () => answer());
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    const choice = within(dialog).getByRole("combobox", { name: "Model connection" });
    await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" });
    await userEvent.selectOptions(choice, "7");
    expect(within(dialog).getByText(/Runs use the model connection Lab server \(llama3.1\), not the provider and model below/)).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "Provider" })).toBeDisabled(); // not silently ignored
    expect(within(dialog).getByRole("combobox", { name: "Model" })).toBeDisabled();
    // the test now asks about the connection chosen, with its own key (#1043)
    expect(within(dialog).getByRole("button", { name: "Test connection" })).toBeEnabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ by: "dana", connection: 7 }));
    expect(await screen.findByText(/^LLM connection: runs on model connection Lab server \(llama3.1\)/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const again = screen.getByRole("dialog");
    expect(within(again).getByRole("combobox", { name: "Model connection" })).toHaveValue("7");
    await userEvent.selectOptions(within(again).getByRole("combobox", { name: "Model connection" }), "");
    expect(within(again).getByRole("combobox", { name: "Provider" })).toBeEnabled();
    await userEvent.click(within(again).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ by: "dana", connection: null }));
  });

  it("shows a reviewer the named connection, and does not let them change it", async () => {
    const { puts } = stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer());
    render(<LlmConnection slug="demo" person="lee" role="reviewer" />);
    expect(await screen.findByText("LLM connection: runs on model connection connection 7, an owner's")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).queryByRole("combobox", { name: "Model connection" })).not.toBeInTheDocument();
    expect(within(dialog).getByText("This review runs on connection 7, an owner's. Only an owner can change or clear it.")).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "Provider" })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: "Save" })).toBeDisabled();
    expect(puts).toEqual([]);
  });
});

describe("LlmConnection: the status bar while a connection is named (H13-6c)", () => {
  it("tests the owner's named connection, not the review's runtime, and says why it is not connected (#1066)", async () => {
    const { checks, connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer({ active: false, reason: "no key" }), SERVER, {
      connectionCheck: () => answer({ active: false, reason: "the provider refused the key (HTTP 401)", model_listed: null }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText("LLM connection: runs on model connection Lab server (llama3.1) · Not connected")).toBeInTheDocument();
    expect(bar).toHaveTextContent("Not connected: the provider refused the key (HTTP 401)");
    expect(bar).toHaveClass("off");
    expect(within(bar).getByRole("button", { name: "Test" })).toBeEnabled();
    expect(connectionChecks).toEqual([7]);
    expect(checks).toEqual([]); // the review's runtime and model are not tested
  });

  it("keeps a connection another owner named when an owner saves the dialog", async () => {
    const { puts } = stub({ ...DEFAULT_CONFIG, connection: 8 }, () => answer());
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = screen.getByRole("dialog");
    await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" });
    expect(within(dialog).getByRole("combobox", { name: "Model connection" })).toHaveValue("8");
    expect(within(dialog).getByRole("option", { name: "connection 8, an owner's" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Test connection" })).toBeDisabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ by: "dana", connection: 8 }));
  });
});

describe("LlmPill", () => {
  it("shows the connection in the header and opens the settings", async () => {
    stub({ ...DEFAULT_CONFIG, runtime: "local", model: "llama3.1" }, () => answer({ runtime: "local", model: "llama3.1", model_listed: true }));
    const onOpen = vi.fn();
    render(<LlmPill slug="demo" onOpen={onOpen} />);
    const pill = await screen.findByRole("button", { name: "LLM connection: Active, llama3.1" });
    await userEvent.click(pill);
    expect(onOpen).toHaveBeenCalled();
  });

  it("tests the person's own named connection, green when it answers, and no provider and model (#615, #1066)", async () => {
    const checks = vi.fn(() => answer({ runtime: "local", model: "llama3.1", model_listed: true }));
    const { connectionChecks } = stub({ ...DEFAULT_CONFIG, runtime: "local", model: "llama3.1", connection: 7 }, checks, SERVER, {
      connectionCheck: () => answer({ model: "llama3.1", model_listed: true }),
    });
    const onOpen = vi.fn();
    render(<LlmPill slug="demo" onOpen={onOpen} />);
    const pill = await screen.findByRole("button", { name: "LLM connection: Connected, llama3.1" });
    expect(pill).toHaveTextContent("LLM · llama3.1");
    expect(pill).toHaveClass("on");
    expect(connectionChecks).toEqual([7]);
    expect(checks).not.toHaveBeenCalled();
    await userEvent.click(pill);
    expect(onOpen).toHaveBeenCalled();
  });
});

/** A server that runs no model of its own (`LITERATE_SERVER_MODELS=off`, #990). */
const OWN_ONLY: ServerConfig = { ...SERVER, runtimes: [], default_runtime: null, server_models: false };

describe("LlmConnection on a server without models of its own (#990)", () => {
  it("tests nothing and asks an owner to choose their own model", async () => {
    const { checks } = stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY);
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    expect(await screen.findByText("LLM connection: no model connection chosen")).toBeInTheDocument();
    expect(screen.getByText(OWN_MODEL_NEEDED)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Test" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    expect(within(dialog).getByText(/This server runs only on your own model\./)).toBeInTheDocument();
    // the provider and model of the server's own are never used here, so they are not shown (#1043)
    expect(within(dialog).queryByLabelText("Provider")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("combobox", { name: "Model" })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Add a connection…" })).toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: "None: the agent cannot run" })).toBeInTheDocument();
    expect(checks).toEqual([]); // the server would refuse the check
  });

  it("tells a reviewer an owner must choose, and the pill says no model is chosen", async () => {
    const { checks } = stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY);
    render(
      <>
        <LlmConnection slug="demo" person="dana" role="reviewer" />
        <LlmPill slug="demo" />
      </>,
    );
    expect(await screen.findByText(OWNER_MUST_CHOOSE)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "LLM connection: no model connection chosen" })).toHaveTextContent("LLM · no model chosen");
    expect(checks).toEqual([]);
  });

  it("says whose key a run bills once a connection is chosen, and never advises None", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    expect(await screen.findByText("Runs bill the key of this connection: the provider charges you.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    expect(await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" })).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: "Model connection" })).toHaveValue("7");
    expect(within(dialog).queryByText(/Choose None above/)).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Provider")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("Test the connection before saving.")).not.toBeInTheDocument();
  });

  it("sends no check while the server has not said whether it runs models of its own", async () => {
    const { checks } = stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY);
    const served = vi.mocked(fetch).getMockImplementation()!;
    let release: () => void = () => {};
    const late = new Promise<void>((resolve) => (release = resolve));
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url) === "/api/config") await late; // the review's config arrives first
      return served(url, init);
    });
    render(
      <>
        <LlmConnection slug="demo" person="dana" role="owner" />
        <LlmPill slug="demo" />
      </>,
    );
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/projects/demo/config", expect.anything()));
    await act(async () => {}); // the review's config is in
    expect(checks).toEqual([]);
    release();
    expect(await screen.findByText(OWN_MODEL_NEEDED)).toBeInTheDocument();
    expect(checks).toEqual([]);
  });
});

describe("LlmConnection: adding and testing a model connection in the dialog (#1043)", () => {
  it("opens the new-connection form for an owner with none, then chooses, tests and saves it", async () => {
    const { puts, added, connectionChecks, checks } = stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY, {
      mine: [],
      connectionCheck: () => answer({ runtime: "openai", model: "gpt-4.1", model_listed: true, models: ["gpt-4.1", "gpt-4o-mini"] }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    const form = await within(dialog).findByRole("form", { name: "A new connection" });
    await userEvent.type(within(form).getByLabelText("Name"), "My OpenAI");
    await userEvent.type(within(form).getByLabelText("Model"), "gpt-4.1");
    await userEvent.type(within(form).getByLabelText("API key"), "sk-test-key-abcd");
    await userEvent.click(within(form).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(added).toEqual([expect.objectContaining({ name: "My OpenAI", kind: "openai", model: "gpt-4.1", api_key: "sk-test-key-abcd" })]));
    expect(await within(dialog).findByRole("combobox", { name: "Model connection" })).toHaveValue("9");
    expect(await within(dialog).findByText(/Connected in 120 ms · 2 models listed/)).toBeInTheDocument();
    expect(connectionChecks).toEqual([9]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts.at(-1)).toMatchObject({ by: "dana", connection: 9 }));
    expect(checks).toEqual([]); // the server's own check is never asked
  });

  it("tests the chosen connection and says why it is not connected", async () => {
    const { connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, {
      connectionCheck: () => answer({ active: false, reason: "cannot reach https://models.example.org/v1/models: ConnectTimeout" }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Test connection" }));
    expect(await within(dialog).findByText(/Not connected: cannot reach https:\/\/models.example.org/)).toBeInTheDocument();
    expect(connectionChecks).toEqual([7, 7]); // the bar's own test (#1066), then the dialog's
  });

  it("goes back to the choice when adding is cancelled, and offers Add again", async () => {
    stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY);
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" });
    expect(within(dialog).queryByRole("form")).not.toBeInTheDocument(); // they have one: not opened at once
    await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection…" }));
    await userEvent.click(within(within(dialog).getByRole("form")).getByRole("button", { name: "Cancel" }));
    expect(within(dialog).getByRole("combobox", { name: "Model connection" })).toHaveValue("");
    expect(within(dialog).getByRole("button", { name: "Add a connection…" })).toBeInTheDocument();
  });
});

describe("LlmConnection: focus after the inline form (#1044 R1-5)", () => {
  it("puts focus on the connection choice when adding is cancelled", async () => {
    stub(DEFAULT_CONFIG, () => answer(), OWN_ONLY);
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    await within(dialog).findByRole("option", { name: "Lab server · llama3.1 (yours)" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection…" }));
    await userEvent.click(within(within(dialog).getByRole("form")).getByRole("button", { name: "Cancel" }));
    expect(within(dialog).getByRole("combobox", { name: "Model connection" })).toHaveFocus();
  });
});

describe("LlmConnection: the chosen connection's model, as in Model connections (#1066)", () => {
  it("changes the chosen connection's model in the review's dialog and tests it", async () => {
    const { added, connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, {
      connectionCheck: () => answer({ model: "qwen2.5", model_listed: true }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    const pick = await within(dialog).findByRole("combobox", { name: "Model for Lab server" });
    await userEvent.selectOptions(pick, "qwen2.5");
    await waitFor(() => expect(added).toEqual([expect.objectContaining({ model: "qwen2.5" })]));
    expect(added[0]).not.toHaveProperty("api_key");
    expect(await within(dialog).findByRole("option", { name: "Lab server · qwen2.5 (yours)" })).toBeInTheDocument();
    await waitFor(() => expect(connectionChecks).toEqual([7, 7])); // the bar's, then the new model's
  });
});

describe("LlmConnection: one view of the connections across the page (#1067 review)", () => {
  const CLAUDE: ModelConnection = { ...MINE[0], id: 11, name: "Claude", kind: "anthropic", model: "claude-x", base_url: null, host: "api.anthropic.com", has_key: true, key_last4: "abcd", free: false };

  it("lists no earlier connection's models for another one that cannot list them (R1-1)", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, {
      mine: [MINE[0], CLAUDE],
      connectionCheck: () => answer(),
      listFor: (id) => (id === 11 ? { active: false, reason: "refused", models: [] } : { active: true, reason: null, models: ["llama3.1", "qwen2.5"] }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await userEvent.click(await screen.findByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    await within(dialog).findByRole("combobox", { name: "Model for Lab server" });
    await userEvent.selectOptions(within(dialog).getByRole("combobox", { name: "Model connection" }), "11");
    await new Promise((r) => setTimeout(r, 30)); // Claude's list has answered, refused
    expect(within(dialog).queryByRole("combobox", { name: /^Model for/ })).toBeNull();
    expect(within(dialog).getByText("claude-x")).toBeInTheDocument();
  });

  it("shows a model changed in the dialog in the header pill too (R1-2)", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    render(
      <>
        <LlmPill slug="demo" />
        <LlmConnection slug="demo" person="dana" role="owner" />
      </>,
    );
    expect(await screen.findByRole("button", { name: /^LLM connection: Connected, llama3.1/ })).toHaveTextContent("LLM · llama3.1");
    await userEvent.click(screen.getByRole("button", { name: "Change…" }));
    const dialog = await screen.findByRole("dialog", { name: "LLM connection" });
    await userEvent.selectOptions(await within(dialog).findByRole("combobox", { name: "Model for Lab server" }), "qwen2.5");
    expect(await screen.findByRole("button", { name: /^LLM connection: Connected, qwen2.5/ })).toHaveTextContent("LLM · qwen2.5");
  });

  it("names and tests a connection added elsewhere on the page, as the header's dialog adds one (R1-2)", async () => {
    const { connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 11 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    render(<LlmPill slug="demo" />);
    expect(await screen.findByRole("button", { name: "LLM connection: not tested: an owner's connection" })).toBeInTheDocument();
    act(() => keepConnection(CLAUDE));
    expect(await screen.findByRole("button", { name: /^LLM connection: Connected, claude-x/ })).toBeInTheDocument();
    expect(connectionChecks).toEqual([11]);
  });

  it("does not test another owner's connection, and says only its owner can (R1-3)", async () => {
    const { connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 8 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    render(
      <>
        <LlmPill slug="demo" />
        <LlmConnection slug="demo" person="dana" role="owner" />
      </>,
    );
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText(/Only its owner can test it/)).toBeInTheDocument();
    for (const tone of ["on", "off", "warn", "checking"]) expect(bar).not.toHaveClass(tone);
    expect(within(bar).queryByRole("button", { name: "Test" })).toBeNull();
    expect(screen.getByRole("button", { name: "LLM connection: not tested: an owner's connection" })).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 30));
    expect(connectionChecks).toEqual([]);
  });

  it("says why an amber result is amber (R1-4)", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, {
      connectionCheck: () => answer({ model: "llama3.1", model_listed: false }),
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText("The provider does not list llama3.1")).toBeInTheDocument();
    expect(bar).toHaveClass("warn");
  });
});

describe("LlmConnection: the connections belong to the account logged in (#1067 review R2-1)", () => {
  it("reads the list again for the next account and shows none of the first one's", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    const first = render(<LlmConnection slug="demo" person="dana" role="owner" />);
    expect(await screen.findByText(/Lab server \(llama3.1\) · Connected/)).toBeInTheDocument();
    first.unmount();
    // Sam logs in from the same tab: Sam has no connections, and connection 7 is Dana's
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { mine: [], connectionCheck: () => answer() });
    const base = vi.mocked(fetch).getMockImplementation()!;
    const reads: string[] = [];
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/auth/login") return new Response(JSON.stringify({ username: "sam", admin: false }), { status: 200 });
      if (String(url) === "/api/connections" && (init?.method ?? "GET") === "GET") reads.push("read");
      return base(url as string, init);
    });
    await api.login("sam", "not-a-real-password");
    render(<LlmConnection slug="demo" person="sam" role="owner" />);
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText(/Only its owner can test it/)).toBeInTheDocument();
    expect(bar).not.toHaveTextContent("Lab server");
    expect(reads).toEqual(["read"]);
  });

  it("reads the list and tests again when the same person logs back in, still on the page (R3-1)", async () => {
    const { connectionChecks } = stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    const base = vi.mocked(fetch).getMockImplementation()!;
    const reads: string[] = [];
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/auth/login") return new Response(JSON.stringify({ username: "dana", admin: false }), { status: 200 });
      if (String(url) === "/api/connections" && (init?.method ?? "GET") === "GET") reads.push("read");
      return base(url as string, init);
    });
    const page = () => (
      <>
        <LlmPill slug="demo" />
        <LlmConnection slug="demo" person="dana" role="owner" />
      </>
    );
    const view = render(page());
    expect(await screen.findByText(/Lab server \(llama3.1\) · Connected/)).toBeInTheDocument();
    await api.login("dana", "not-a-real-password");
    view.rerender(page());
    expect(await screen.findByText(/Lab server \(llama3.1\) · Connected/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /^LLM connection: Connected, llama3.1/ })).toBeInTheDocument();
    await waitFor(() => expect(reads).toEqual(["read", "read"]));
    expect(connectionChecks).toEqual([7, 7]);
  });

  it("drops a list read for the account before, answered after the next one logged in (R3-3)", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    const base = vi.mocked(fetch).getMockImplementation()!;
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    let first = true;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/auth/login") return new Response(JSON.stringify({ username: "sam", admin: false }), { status: 200 });
      if (String(url) === "/api/connections" && (init?.method ?? "GET") === "GET") {
        if (first) {
          first = false;
          await held; // Dana's read, slow
          return new Response(JSON.stringify(MINE), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 }); // Sam's
      }
      return base(url as string, init);
    });
    const view = render(<LlmConnection slug="demo" person="dana" role="owner" />);
    await screen.findByRole("region", { name: "LLM connection" });
    await api.login("sam", "not-a-real-password");
    view.unmount();
    render(<LlmConnection slug="demo" person="sam" role="owner" />);
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText(/Only its owner can test it/)).toBeInTheDocument();
    release();
    await new Promise((r) => setTimeout(r, 30));
    expect(bar).not.toHaveTextContent("Lab server");
  });

  it("reads the whole list when a connection is added after a failed read (R2-2)", async () => {
    stub({ ...DEFAULT_CONFIG, connection: 7 }, () => answer(), OWN_ONLY, { connectionCheck: () => answer() });
    const base = vi.mocked(fetch).getMockImplementation()!;
    let fail = true;
    vi.mocked(fetch).mockImplementation(async (url: string | URL | Request, init?: RequestInit) => {
      if (String(url) === "/api/connections" && (init?.method ?? "GET") === "GET" && fail) {
        fail = false;
        return new Response(JSON.stringify({ detail: "down" }), { status: 500 });
      }
      return base(url as string, init);
    });
    render(<LlmConnection slug="demo" person="dana" role="owner" />);
    const bar = await screen.findByRole("region", { name: "LLM connection" });
    expect(await within(bar).findByText(/Your connections cannot be read/)).toBeInTheDocument();
    act(() => keepConnection({ ...MINE[0], id: 12, name: "New one" }));
    // the whole list is read again, so the review's own connection 7 comes back with it
    expect(await within(bar).findByText(/Lab server \(llama3.1\) · Connected/)).toBeInTheDocument();
  });
});

