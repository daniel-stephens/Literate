import { CanWrite } from "../../access";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import MissRate, { withInterval } from "./MissRate";
import type { MissRateFact } from "./filterView";

const TITLES = new Map([
  ["p-1", "MDBench"],
  ["p-2", "EnronQA"],
]);
const OPEN: MissRateFact = {
  by: "dana",
  draws: 1,
  sample: ["p-1", "p-2", "p-3"],
  population: 50,
  checked: ["p-3"],
  misses: [],
  checkers: ["dana"],
  unchecked_excludes: 49,
  included: 10,
  found_unsure: 0,
  rate: 0,
  rate_low: 0,
  rate_high: 0.7935,
  recall: 1,
  recall_low: 0.2046,
  recall_high: 1,
  complete: false,
  remaining: ["p-1", "p-2"],
};
const DONE: MissRateFact = {
  ...OPEN,
  sample: Array.from({ length: 30 }, (_, i) => `s-${i}`),
  checked: Array.from({ length: 30 }, (_, i) => `s-${i}`),
  misses: ["s-1"],
  unchecked_excludes: 20,
  included: 11,
  found_unsure: 1,
  rate: 1 / 30,
  rate_low: 0.0059,
  rate_high: 0.1667,
  recall: 0.9474,
  recall_low: 0.7826,
  recall_high: 0.9903,
  complete: true,
  remaining: [],
};

function server(routes: Record<string, unknown>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const key = `${method} ${path}`;
      if (key in routes) return new Response(JSON.stringify(routes[key]), { status: 200 });
      return new Response(JSON.stringify({ detail: `refused: ${key}` }), { status: 409 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

function show(check: MissRateFact | null, unchecked: number, person = "dana", blocked: string | null = null) {
  const onOpen = vi.fn();
  const onChanged = vi.fn();
  render(<MissRate slug="demo" person={person} check={check} unchecked={unchecked} titles={TITLES} onOpen={onOpen} onChanged={onChanged} blocked={blocked} />);
  return { panel: screen.queryByRole("region", { name: "Miss-rate check" }), onOpen, onChanged };
}

describe("MissRate (H13-9b)", () => {
  it("is not shown when the agent excluded nothing on its own", () => {
    expect(show(null, 0).panel).toBeNull();
  });

  it("offers to draw a sample of the agent's unchecked excludes", async () => {
    const calls = server({ "POST /projects/demo/screening/miss-rate": { sample: ["p-1"] } });
    const { panel, onChanged } = show(null, 48);
    expect(panel).toHaveTextContent("The agent excluded 48 papers that no person has looked at.");
    expect(panel).toHaveTextContent("This is optional.");
    const size = within(panel!).getByLabelText("Papers to sample");
    expect(size).toHaveValue(30);
    const draw = within(panel!).getByRole("button", { name: "Draw a sample" });
    await userEvent.clear(size);
    expect(draw).toBeDisabled(); // no size
    await userEvent.type(size, "501");
    expect(draw).toBeDisabled(); // over the most the server takes
    await userEvent.clear(size);
    await userEvent.type(size, "60");
    expect(panel).toHaveTextContent("Drawn at random from the 48 papers the agent excluded that no person has decided (all of them).");
    await userEvent.click(draw);
    expect(calls).toEqual([{ method: "POST", path: "/projects/demo/screening/miss-rate", body: { by: "dana", size: 60 } }]);
    expect(onChanged).toHaveBeenCalled();
  });

  it("offers a read-only member no draw, and shows a refusal", async () => {
    server({});
    render(
      <CanWrite.Provider value={false}>
        <MissRate slug="demo" person="rita" check={null} unchecked={5} titles={TITLES} onOpen={vi.fn()} onChanged={vi.fn()} blocked={null} />
      </CanWrite.Provider>,
    );
    const readOnly = screen.getByRole("region", { name: "Miss-rate check" });
    expect(within(readOnly).getByRole("button", { name: "Draw a sample" })).toBeDisabled();
    cleanup();
    const { panel, onChanged } = show(null, 5);
    await userEvent.click(within(panel!).getByRole("button", { name: "Draw a sample" }));
    expect(await within(panel!).findByRole("alert")).toHaveTextContent("refused: POST /projects/demo/screening/miss-rate");
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("does not draw while something blocks it, and says why", () => {
    server({});
    const { panel } = show(null, 5, "dana", "Finish the blind check first.");
    expect(within(panel!).getByRole("button", { name: "Draw a sample" })).toBeDisabled();
    expect(panel).toHaveTextContent("Finish the blind check first.");
  });

  it("lists the sampled papers still to decide and opens one", async () => {
    server({});
    const { panel, onOpen } = show(OPEN, 49);
    expect(panel).toHaveTextContent("1 of 3 sampled papers checked · 0 should not have been excluded");
    expect(panel).toHaveTextContent("it is not a blind second screening");
    expect(within(panel!).queryByRole("button", { name: /Draw/ })).toBeNull(); // finish this sample first
    await userEvent.click(within(panel!).getByRole("button", { name: "EnronQA" }));
    expect(onOpen).toHaveBeenCalledWith("p-2");
    // the estimate so far, with how wide it still is
    expect(panel).toHaveTextContent("0.0% (95% interval 0.0% to 79.3%)");
  });

  it("gives the estimates with their intervals and offers a further sample", () => {
    server({});
    const { panel } = show(DONE, 20);
    expect(panel).toHaveTextContent("30 of 30 sampled papers checked · 1 should not have been excluded");
    expect(panel).toHaveTextContent("Estimated share of the agent's excludes that are relevant3.3% (95% interval 0.6% to 16.7%)");
    expect(panel).toHaveTextContent("Estimated recall of this screening94.7% (95% interval 78.3% to 99.0%)");
    expect(panel).toHaveTextContent("from 12 relevant papers found and 20 agent excludes still unchecked");
    expect(within(panel!).getByRole("button", { name: "Draw more" })).toBeEnabled();
    expect(panel).toHaveTextContent("A further sample is pooled with this one.");
  });

  it("offers no further sample when every exclude is checked, and says when nothing is known", () => {
    server({});
    const { panel } = show({ ...DONE, unchecked_excludes: 0 }, 0);
    expect(within(panel!).queryByRole("button", { name: "Draw more" })).toBeNull();
    expect(withInterval(null, null, null)).toBe("not known (95% interval not known to not known)");
  });
});
