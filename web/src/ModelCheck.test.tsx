import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ModelCheck, { checkedModel } from "./ModelCheck";
import type { ModelCheck as Check, ModelConnection } from "./api";

const RESULT: Check = {
  model: "gpt-4.1",
  runtime: "openai",
  connection: null,
  connection_name: null,
  by: "dana",
  seed: 0,
  size: 30,
  papers: ["p-1", "p-2"],
  n: 28,
  agreement: 0.75,
  kappa: 0.5,
  disagreements: [
    { paper_id: "p-2", title: "EnronQA", person: "exclude", model: "include", reason: "Evaluates an LLM on email." },
  ],
  not_judged: ["p-9", "p-10"],
  stopped: "budget",
  cost_usd: 0.42,
  protocol_version: 1,
  guide_version: null,
  time: "2026-12-24T10:00:00Z",
};

const MINE: ModelConnection[] = [
  { id: 7, name: "Lab server", kind: "openai-compatible", model: "llama3.1", base_url: "https://models.example.org/v1", host: "models.example.org", has_key: false, key_last4: null, price_in: null, price_out: null, free: true },
];

const ESTIMATE = {
  run: "screening.model_check",
  checkpoint: "filter",
  items: 30,
  unit: "paper",
  tokens_in_per_item: 3000,
  tokens_out_per_item: 500,
  source: "defaults",
  history_runs: 0,
  runtime: "openai",
  model: "gpt-4o-mini",
  estimates: [{ model: "gpt-4o-mini", low_usd: 0.05, high_usd: 0.2, configured: true, price_source: "table" }],
  budget_usd: 25,
  spent_usd: 1,
  left_usd: 24,
  fits: "yes",
};

/** A server whose routes answer as given; a ``[status, body]`` answers with that status. */
function server(routes: Record<string, unknown>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = `${method} ${path.split("?")[0]}`;
      const found = routes[key];
      if (found === undefined) return new Response(JSON.stringify({ detail: "no" }), { status: 404 });
      const [status, body] = Array.isArray(found) && typeof found[0] === "number" ? found : [200, found];
      const value = typeof body === "function" ? (body as () => unknown)() : body;
      return new Response(JSON.stringify(value), { status: status as number });
    }),
  );
  return calls;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ModelCheck", () => {
  it("shows the estimate for the size first, starts the check, follows the job and shows its result", async () => {
    let done = false;
    const calls = server({
      "GET /projects/demo/screening/model-check": () => ({ checks: done ? [RESULT] : [] }),
      "GET /config": { runtimes: [{ name: "openai", default_model: "gpt-4.1", ready: true, reason: null }], connectors: [], problems: [] },
      "GET /projects/demo/cost-estimate": ESTIMATE,
      "POST /projects/demo/screening/model-check": { job_id: "j-1" },
      "GET /projects/demo/jobs/j-1": () => {
        done = true;
        return { id: "j-1", state: "done", result: { ok: true } };
      },
    });
    render(<ModelCheck slug="demo" person="dana" owner={false} />);
    const panel = screen.getByRole("region", { name: "Check a model" });
    const size = within(panel).getByRole("spinbutton", { name: "Papers" });
    await userEvent.clear(size);
    await userEvent.type(size, "30");
    const estimate = await within(panel).findByRole("region", { name: "Cost estimate of the model check" });
    expect(estimate).toHaveTextContent("Estimated cost on gpt-4o-mini: $0.05 to $0.20 for 30 papers.");
    expect(calls.some((c) => c.path === "/projects/demo/cost-estimate?run=screening.model_check&size=30")).toBe(true);
    await userEvent.selectOptions(within(panel).getByRole("combobox", { name: "Model" }), "runtime:openai");
    expect(within(panel).queryByRole("option", { name: /your connection/ })).not.toBeInTheDocument(); // not an owner
    await userEvent.click(within(panel).getByRole("button", { name: "Check the model" }));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ by: "dana", runtime: "openai", model: "gpt-4.1", size: 30 });

    const result = await within(panel).findByRole("article", { name: "Check of OpenAI API · gpt-4.1" }, { timeout: 3000 });
    expect(result).toHaveTextContent("Agreement75% of 28 papers");
    expect(result).toHaveTextContent("Cohen's κ0.50");
    expect(result).toHaveTextContent("Not judged2");
    expect(result).toHaveTextContent("Stopped early (the budget ran out): only 28 of 30 papers were judged.");
    const row = within(result).getByRole("row", { name: /EnronQA/ });
    expect(row).toHaveTextContent("EnronQAexcludeincludeEvaluates an LLM on email.");
  });

  it("lets an owner check one of their connections, and shows the server's refusal in words", async () => {
    const calls = server({
      "GET /projects/demo/screening/model-check": { checks: [] },
      "GET /config": { runtimes: [], connectors: [], problems: [] },
      "GET /connections": MINE,
      "POST /projects/demo/screening/model-check": [
        422,
        { detail: "a model check needs at least 10 papers you have included or excluded at title/abstract; you have decided 4" },
      ],
    });
    render(<ModelCheck slug="demo" person="dana" owner />);
    const panel = screen.getByRole("region", { name: "Check a model" });
    await within(panel).findByRole("option", { name: "Lab server · llama3.1 (your connection)" });
    await userEvent.selectOptions(within(panel).getByRole("combobox", { name: "Model" }), "connection:7");
    await userEvent.click(within(panel).getByRole("button", { name: "Check the model" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("you have decided 4");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ by: "dana", connection: 7, size: 20 });
  });

  it("takes 10 to 50 papers only, and shows the estimate only for a size it takes", async () => {
    server({ "GET /projects/demo/screening/model-check": { checks: [] }, "GET /projects/demo/cost-estimate": ESTIMATE });
    render(<ModelCheck slug="demo" person="dana" owner={false} />);
    expect(await screen.findByRole("region", { name: "Cost estimate of the model check" })).toBeInTheDocument(); // 20
    const size = screen.getByRole("spinbutton", { name: "Papers" });
    await userEvent.clear(size);
    await userEvent.type(size, "9");
    expect(screen.getByRole("button", { name: "Check the model" })).toBeDisabled();
    expect(screen.getByText(/A check takes 10 to 50 papers/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Cost estimate of the model check" })).not.toBeInTheDocument();
  });

  it("keeps saying an owner's connections cannot be read after a check is started", async () => {
    server({
      "GET /projects/demo/screening/model-check": { checks: [] },
      "GET /connections": [500, { detail: "the key store is down" }],
      "POST /projects/demo/screening/model-check": [422, { detail: "a model check needs an adopted protocol and your screening" }],
    });
    render(<ModelCheck slug="demo" person="dana" owner />);
    expect(await screen.findByText("Your model connections cannot be read: the key store is down")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check the model" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("a model check needs an adopted protocol");
    expect(screen.getByText("Your model connections cannot be read: the key store is down")).toBeInTheDocument();
  });

  it("names a connection's check by the connection", () => {
    expect(checkedModel({ ...RESULT, connection: 7, connection_name: "Lab server", model: "llama3.1" })).toBe("Lab server (llama3.1)");
  });
});
