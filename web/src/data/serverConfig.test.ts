import { afterEach, describe, expect, it, vi } from "vitest";
import { forgetServerConfig, loadServerConfig } from "./serverConfig";

const CONFIG = { runtimes: [], connectors: [], budget_usd: 25 };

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

  it("asks again after forgetServerConfig", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(CONFIG), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await loadServerConfig();
    forgetServerConfig();
    await loadServerConfig();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
