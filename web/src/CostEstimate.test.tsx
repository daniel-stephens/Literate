import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CostEstimate, usd, warningText } from "./CostEstimate";
import type { CostEstimate as Estimate } from "./api";
import { FakeEventSource } from "./setupTests";

const ESTIMATE: Estimate = {
  run: "review",
  checkpoint: "review",
  items: 1,
  unit: "paper",
  tokens_in_per_item: 3000,
  tokens_out_per_item: 500,
  source: "history",
  history_runs: 2,
  runtime: "openai",
  model: "gpt-4o-mini",
  estimates: [
    { model: "gpt-4o-mini", low_usd: 0.004, high_usd: 0.5, configured: true, price_source: "table" },
    { model: "gpt-4o", low_usd: 1, high_usd: 2, configured: false, price_source: "table" },
    { model: "mystery", low_usd: 3, high_usd: 6, configured: false, price_source: "fallback" },
  ],
  budget_usd: 5,
  spent_usd: 4.6,
  left_usd: 0.4,
  fits: "maybe",
};

function answer(body: unknown, status = 200) {
  const fetch = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

afterEach(() => vi.unstubAllGlobals());

describe("CostEstimate", () => {
  it("asks for the run's estimate and shows the range, the budget, what is left and the other models", async () => {
    const fetch = answer(ESTIMATE);
    render(<CostEstimate slug="demo" run="review" />);
    const panel = await screen.findByRole("region", { name: "Cost estimate" });
    expect((fetch.mock.calls as unknown[][])[0][0]).toBe("/api/projects/demo/cost-estimate?run=review");
    expect(panel).toHaveTextContent("Estimated cost on gpt-4o-mini: under $0.01 to $0.50 for 1 paper. Budget $5.00, $0.40 left.");
    expect(panel).toHaveTextContent("It may not fit the budget: the high estimate is more than the $0.40 left");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("On other models").closest("details")).not.toHaveAttribute("open");
    expect(panel).toHaveTextContent("gpt-4o: $1.00 to $2.00");
    expect(panel).toHaveTextContent("mystery: $3.00 to $6.00 (no listed price; priced high to be safe)");
  });

  it("says no price when the runtime has no configured model (the fake runtime)", async () => {
    answer({ ...ESTIMATE, runtime: "fake", estimates: ESTIMATE.estimates.slice(1), items: 4 });
    render(<CostEstimate slug="demo" run="review" />);
    const panel = await screen.findByRole("region", { name: "Cost estimate" });
    expect(panel).toHaveTextContent("No price for the fake runtime, so no estimate for 4 papers. Budget $5.00, $0.40 left.");
    expect(panel).not.toHaveTextContent("It may not fit");
  });

  it("shows nothing when the estimate cannot be had (a server without the route)", async () => {
    const fetch = answer({ detail: "Not found" }, 404);
    const { container } = render(<CostEstimate slug="demo" run="review" />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await act(async () => undefined);
    expect(screen.queryByRole("region", { name: "Cost estimate" })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(container.textContent).toBe("");
  });

  it("hides the estimate during a run and shows each budget warning once", async () => {
    answer(ESTIMATE);
    const { rerender } = render(<CostEstimate slug="demo" run="review" />);
    expect(await screen.findByRole("region", { name: "Cost estimate" })).toBeInTheDocument();
    rerender(<CostEstimate slug="demo" run="review" running />);
    const record = (threshold: number, message: string) =>
      JSON.stringify({ kind: "budget.warning", data: { threshold, budget_usd: 5, spent_usd: 4, message } });
    act(() => {
      FakeEventSource.emit("budget.warning", record(0.8, "80% of the budget is spent: $4.00 of $5.00"));
      FakeEventSource.emit("budget.warning", record(0.8, "80% of the budget is spent: $4.00 of $5.00"));
      FakeEventSource.emit("budget.warning", record(0.95, "95% of the budget is spent: $4.75 of $5.00"));
    });
    const status = screen.getByRole("status", { name: "Budget warnings during the run" });
    expect([...status.querySelectorAll("p")].map((p) => p.textContent)).toEqual([
      "Budget warning: 80% of the budget is spent: $4.00 of $5.00",
      "Budget warning: 95% of the budget is spent: $4.75 of $5.00",
    ]);
    expect(screen.queryByRole("region", { name: "Cost estimate" })).not.toBeInTheDocument();
  });

  it("formats dollars and reads a warning's message, ignoring a record without one", () => {
    expect(usd(0)).toBe("$0.00");
    expect(usd(0.004)).toBe("under $0.01");
    expect(usd(12.345)).toBe("$12.35");
    expect(warningText(JSON.stringify({ data: { message: "hi" } }))).toBe("hi");
    expect(warningText(JSON.stringify({ data: {} }))).toBeNull();
    expect(warningText("not json")).toBeNull();
    expect(warningText(undefined)).toBeNull();
  });
});
