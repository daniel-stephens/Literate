import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { reading } from "./data/reads";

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

  it("asks once for a review's status wanted twice in the same step, and again after it (#986)", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ slug: "demo" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const [one, two] = [api.status("demo"), api.status("demo")];
    void api.status("other");
    expect(await one).toEqual(await two);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await api.status("demo");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("counts a review's reads while they are under way, failed ones too, but no write and no job (#986)", async () => {
    let answer: (response: Response) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => (answer = resolve))));
    const read = api.papers("demo").catch(() => "failed");
    expect(reading("demo")).toBe(true);
    answer(new Response("{}", { status: 500 }));
    expect(await read).toBe("failed");
    expect(reading("demo")).toBe(false);
    void api.job("demo", "job-1");
    void api.chat("demo", "hi");
    expect(reading("demo")).toBe(false);
  });
});
