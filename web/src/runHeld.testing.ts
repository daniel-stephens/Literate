// For tests: the server runs no model of its own and the review names no model connection (#995),
// whatever fake server the test stubbed, so StageView holds every agent run for an owner.
import { vi } from "vitest";

/** Wrap the stubbed `fetch` so `GET /api/config` answers `server_models: false` and
 * `GET /api/projects/<slug>` answers `role: "owner"`. Call it after the test has stubbed `fetch`;
 * the review's own config must not name a connection (the fixtures' configs do not). */
export function withoutModelConnection(): void {
  const stubbed = vi.mocked(fetch).getMockImplementation();
  if (stubbed === undefined) throw new Error("stub fetch before withoutModelConnection()");
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    const answer = await stubbed(url, init);
    if ((init?.method ?? "GET") !== "GET" || !answer.ok) return answer;
    const path = String(url);
    const config = path === "/api/config";
    const project = /^\/api\/projects\/[^/]+$/.test(path);
    if (!config && !project) return answer;
    const body = await answer.json();
    const extra = config ? { server_models: false } : { role: "owner" };
    return new Response(JSON.stringify({ ...body, ...extra }), { status: 200 });
  });
}
