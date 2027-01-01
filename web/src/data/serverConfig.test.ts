import { afterEach, describe, expect, it, vi } from "vitest";
import { forgetServerConfig, loadServerConfig } from "./serverConfig";

const CONFIG = { runtimes: [], budget_usd: 25 }; // no `connectors`: the server may drop them (#978)

afterEach(() => vi.unstubAllGlobals());

describe("loadServerConfig (#197)", () => {
  it("asks the server once however many callers there are, and gives each the same answer", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(CONFIG), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const [a, b] = await Promise.all([loadServerConfig(), loadServerConfig()]);
    const c = await loadServerConfig();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/config", expect.anything());
    expect(a).toEqual(CONFIG);
    expect(b).toBe(a);
    expect(c).toBe(a);
  });

  it("gives every waiting caller a failure, forgets it, and asks again for the next caller", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "down for a moment" }), { status: 503 }))
      .mockResolvedValue(new Response(JSON.stringify(CONFIG), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const [first, second] = await Promise.allSettled([loadServerConfig(), loadServerConfig()]);
    expect(first).toMatchObject({ status: "rejected", reason: expect.objectContaining({ message: "down for a moment" }) });
    expect(second.status).toBe("rejected");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await expect(loadServerConfig()).resolves.toEqual(CONFIG);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not keep an answer that names problems in the server's settings, or one it cannot read", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...CONFIG, problems: ["LITERATE_BUDGET_USD is not a number"] }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ models: [] }), { status: 200 })) // an older server's shape
      .mockResolvedValue(new Response(JSON.stringify(CONFIG), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    // whoever is waiting still gets the answer, problems and all
    const [a, b] = await Promise.all([loadServerConfig(), loadServerConfig()]);
    expect(a.problems).toEqual(["LITERATE_BUDGET_USD is not a number"]);
    expect(b).toBe(a);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await loadServerConfig(); // the next visit asks again: the unreadable answer
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await expect(loadServerConfig()).resolves.toEqual(CONFIG); // and again: now a good one
    expect(fetchMock).toHaveBeenCalledTimes(3);
    await loadServerConfig(); // a good answer is kept
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("asks again after forgetServerConfig", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(CONFIG), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await loadServerConfig();
    forgetServerConfig();
    await loadServerConfig();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
