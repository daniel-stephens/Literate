import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("api", () => {
  it("sends no runtime or model with scoping and chat: the server reads the review config", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ job_id: "j" }), { status: 202 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.runScoping("demo", "books");
    await api.chat("demo", "hi");
    const bodies = fetchMock.mock.calls.map((call) => JSON.parse(String(((call as unknown[])[1] as RequestInit).body)));
    expect(bodies).toEqual([{ request: "books" }, { text: "hi" }]);
  });

  it("names the databases to test only when asked for some", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ connectors: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.checkConnectors();
    await api.checkConnectors(["arxiv"]);
    const bodies = fetchMock.mock.calls.map((call) => JSON.parse(String(((call as unknown[])[1] as RequestInit).body)));
    expect(bodies).toEqual([{}, { names: ["arxiv"] }]);
  });
});
