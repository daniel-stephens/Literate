import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import BlindCheck, { sentence } from "./BlindCheck";
import type { BlindCheckFact } from "./filterView";
import { OWN_MODEL_NEEDED, RunHeld } from "../../access";

const TITLES = new Map([
  ["p-1", "MDBench"],
  ["p-2", "EnronQA"],
]);
const FAILED: BlindCheckFact = {
  status: "failed",
  papers: ["p-1", "p-2"],
  latest: { papers: ["p-1", "p-2"], n: 10, agreement: 0.6, kappa: 0.2, passed: false, accepted: null },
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
      return new Response(JSON.stringify({ detail: `unexpected ${key}` }), { status: 404 });
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

function show(check: BlindCheckFact, person = "dana", labelled: string[] = []) {
  const onOpen = vi.fn();
  const onChanged = vi.fn();
  render(
    <BlindCheck
      slug="demo"
      person={person}
      check={check}
      labelled={new Set(labelled)}
      titles={TITLES}
      onOpen={onOpen}
      onChanged={onChanged}
    />,
  );
  return { panel: screen.getByRole("region", { name: "Blind check" }), onOpen, onChanged };
}

describe("BlindCheck (H3-6b)", () => {
  it("lists the papers to label blind and opens one in the queue", async () => {
    server({});
    const { panel, onOpen } = show({ status: "pending", papers: ["p-1", "p-2"], latest: null }, "dana", ["p-1"]);
    expect(within(panel).getByText(/before you see what the agent says/)).toBeInTheDocument();
    expect(within(panel).getByText("1 of 2")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "MDBench" })).toBeNull(); // labelled already
    await userEvent.click(within(panel).getByRole("button", { name: "EnronQA" }));
    expect(onOpen).toHaveBeenCalledWith("p-2");
  });

  it("shows a passed check", () => {
    server({});
    const { panel } = show({ ...FAILED, status: "passed", latest: { ...FAILED.latest!, kappa: 0.8, agreement: 0.9, passed: true } });
    expect(within(panel).getByText(/agreement 90%, Cohen's κ 0.80/)).toBeInTheDocument();
    expect(within(panel).getByText(/the agent screens the rest by itself/)).toBeInTheDocument();
    expect(within(panel).queryByText("Choose how to go on:")).toBeNull();
  });

  it("offers the three choices on a failed check and goes ahead with a reason", async () => {
    const calls = server({ "POST /projects/demo/screening/check/accept": { accepted: "borderline" } });
    const { panel, onChanged } = show(FAILED);
    expect(within(panel).getByText(/Below 0.7: the agent does not screen the rest by itself/)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Start another round" })).toBeInTheDocument();
    expect(within(panel).getByText(/Screen the rest yourself/)).toBeInTheDocument();
    const go = within(panel).getByRole("button", { name: "Go ahead with this reason" });
    expect(go).toBeDisabled();
    await userEvent.type(within(panel).getByLabelText("Why you go ahead"), "borderline papers");
    await userEvent.click(go);
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ by: "dana", reason: "borderline papers" });
    expect(onChanged).toHaveBeenCalled();
  });

  it("starts another round from a failed check", async () => {
    const calls = server({
      "POST /projects/demo/screening/rounds": { job_id: "job-r" },
      "GET /projects/demo/jobs/job-r": { job_id: "job-r", state: "running" },
    });
    const { panel } = show(FAILED);
    await userEvent.click(within(panel).getByRole("button", { name: "Start another round" }));
    expect(await within(panel).findByText("The filter agent is choosing the next round…")).toBeInTheDocument();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(["/projects/demo/screening/rounds"]);
  });

  it("holds another round, with the reason, and leaves going ahead open, without a model connection (#995)", async () => {
    const calls = server({});
    render(
      <RunHeld.Provider value={OWN_MODEL_NEEDED}>
        <BlindCheck slug="demo" person="dana" check={FAILED} labelled={new Set()} titles={TITLES} onOpen={vi.fn()} onChanged={vi.fn()} />
      </RunHeld.Provider>,
    );
    const panel = screen.getByRole("region", { name: "Blind check" });
    const again = within(panel).getByRole("button", { name: "Start another round" });
    expect(again).toBeDisabled();
    expect(again).toHaveAttribute("title", OWN_MODEL_NEEDED);
    await userEvent.type(within(panel).getByLabelText("Why you go ahead"), "borderline papers");
    expect(within(panel).getByRole("button", { name: "Go ahead with this reason" })).toBeEnabled(); // calls no model
    expect(calls).toEqual([]);
  });

  it("shows the reason after going ahead and says to run again", () => {
    server({});
    const { panel } = show({ ...FAILED, status: "accepted", latest: { ...FAILED.latest!, accepted: "borderline papers" } });
    expect(within(panel).getByText(/you went ahead:/)).toBeInTheDocument();
    expect(within(panel).getByText(/borderline papers/)).toBeInTheDocument();
    expect(within(panel).getByText(/Run the filter again to screen the rest/)).toBeInTheDocument();
  });

  it("renders nothing when no check is possible", () => {
    server({});
    render(
      <BlindCheck
        slug="demo"
        person="dana"
        check={{ status: "none", papers: [], latest: null }}
        labelled={new Set()}
        titles={TITLES}
        onOpen={vi.fn()}
        onChanged={vi.fn()}
      />,
    );
    expect(screen.queryByRole("region", { name: "Blind check" })).toBeNull();
  });

  it("ends a reason with a full stop before the next sentence", () => {
    expect(sentence("borderline papers")).toBe("borderline papers.");
    expect(sentence("borderline papers.")).toBe("borderline papers.");
    expect(sentence(" why not? ")).toBe("why not?");
  });
});
