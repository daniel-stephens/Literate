// For tests: the project's status says the person's role is read-only (H12-2b), whatever fake
// server the test stubbed. A logged-in person always has a name, so a read-only member, not a blank
// name, is how a control comes to be offered and refused (#823).
import { vi } from "vitest";

/** Wrap the stubbed `fetch` so `GET /api/projects/<slug>` answers with `role: "read-only"`. Call it
 * after the test has stubbed `fetch`. */
export function asReadOnlyMember(): void {
  const stubbed = vi.mocked(fetch).getMockImplementation();
  if (stubbed === undefined) throw new Error("stub fetch before asReadOnlyMember()");
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    const answer = await stubbed(url, init);
    const project = /^\/api\/projects\/[^/]+$/.test(String(url)) && (init?.method ?? "GET") === "GET";
    if (!project || !answer.ok) return answer;
    const status = await answer.json();
    return new Response(JSON.stringify({ ...status, role: "read-only" }), { status: 200 });
  });
}
