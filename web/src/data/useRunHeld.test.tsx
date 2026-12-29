import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Held, OWN_MODEL_NEEDED, OWNER_MUST_CHOOSE, RunHeld, type Role, useRunWait } from "../access";
import { announceConfig } from "../reviewConfig";
import { useRunHeld } from "./useRunHeld";

const REVIEW = { runtime: null, model: null, base_url: null, databases: null, budget_usd: null, connection: null };
const SERVER = { runtimes: [], connectors: [], problems: [], budget_usd: 25 };

/** A server answering ``/api/config`` with ``server`` and the review's config with ``review``. */
function serve(server: unknown, review: unknown = REVIEW, reviewStatus = 200) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string | URL | Request) => {
      const path = String(url);
      if (path === "/api/config") return new Response(JSON.stringify(server), { status: 200 });
      if (path === "/api/projects/demo/config") return new Response(JSON.stringify(review), { status: reviewStatus });
      return new Response("{}", { status: 404 });
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("useRunHeld (#995)", () => {
  it.each<[Role, string]>([
    ["owner", OWN_MODEL_NEEDED],
    ["reviewer", OWNER_MUST_CHOOSE],
  ])("holds a run for an %s when the server runs no model and the review has no connection", async (role, says) => {
    serve({ ...SERVER, server_models: false });
    const { result } = renderHook(() => useRunHeld("demo", role));
    await waitFor(() => expect(result.current).toBe(says));
  });

  it("clears as soon as an owner chooses a connection, without a reload", async () => {
    serve({ ...SERVER, server_models: false });
    const { result } = renderHook(() => useRunHeld("demo", "owner"));
    await waitFor(() => expect(result.current).toBe(OWN_MODEL_NEEDED));
    act(() => announceConfig("demo", { ...REVIEW, connection: 7 }));
    expect(result.current).toBeNull();
    expect(fetch).toHaveBeenCalledTimes(2); // nothing read again
  });

  it.each([
    ["the server runs its own models", { ...SERVER, server_models: true }, REVIEW, 200, "owner"],
    ["an older server does not say", SERVER, REVIEW, 200, "owner"],
    ["the review has a connection", { ...SERVER, server_models: false }, { ...REVIEW, connection: 3 }, 200, "owner"],
    ["the review's config failed to load", { ...SERVER, server_models: false }, { detail: "unreadable" }, 500, "owner"],
    ["the role is not known yet", { ...SERVER, server_models: false }, REVIEW, 200, undefined],
    ["the member is read-only (their role holds every write)", { ...SERVER, server_models: false }, REVIEW, 200, "read-only"],
  ] as const)("holds nothing when %s", async (_, server, review, status, role) => {
    serve(server, review, status);
    const { result } = renderHook(() => useRunHeld("demo", role as Role | undefined));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    await act(async () => {}); // let both answers settle
    expect(result.current).toBeNull();
  });

  it("holds nothing while the configs load: no guess, the server's 409 is the guard", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const { result } = renderHook(() => useRunHeld("demo", "owner"));
    expect(result.current).toBeNull();
  });
});

describe("useRunWait (#995)", () => {
  function Reason() {
    return <p>{useRunWait() ?? "free"}</p>;
  }
  const within = (held: string | null, runHeld: string | null): ReactNode => (
    <Held.Provider value={held}>
      <RunHeld.Provider value={runHeld}>
        <Reason />
      </RunHeld.Provider>
    </Held.Provider>
  );

  it("gives one reason: the running job first, then the missing connection", () => {
    const { rerender } = render(within("The agent is drafting.", OWN_MODEL_NEEDED));
    expect(screen.getByText("The agent is drafting.")).toBeInTheDocument();
    expect(screen.queryByText(OWN_MODEL_NEEDED)).not.toBeInTheDocument();
    rerender(within(null, OWN_MODEL_NEEDED));
    expect(screen.getByText(OWN_MODEL_NEEDED)).toBeInTheDocument();
    rerender(within(null, null));
    expect(screen.getByText("free")).toBeInTheDocument();
  });
});
