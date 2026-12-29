// The reads of a review that are under way (#986). `api.ts` counts them in and out; the review's
// event stream (`events.ts`) waits for them before it sets off the next refresh, so a server that
// answers slowly is asked for one refresh at a time and not for one more every second.

const underWay = new Map<string, number>();
const waiting = new Map<string, Set<() => void>>();

/** The review (its slug as it is in the address) a request of `api.ts` reads; null for a write, for
 * anything that is not a review's, and for a job's state, which is asked for again and again. */
export function readOf(method: string, path: string): string | null {
  if (method !== "GET" || path.includes("/jobs/")) return null;
  return /^\/projects\/([^/?]+)/.exec(path)?.[1] ?? null;
}

/** Count a read of `slug` in; call what it returns, once, when the read has ended either way. */
export function startRead(slug: string): () => void {
  underWay.set(slug, (underWay.get(slug) ?? 0) + 1);
  return () => {
    const left = (underWay.get(slug) ?? 1) - 1;
    if (left > 0) {
      underWay.set(slug, left);
      return;
    }
    underWay.delete(slug);
    for (const tell of [...(waiting.get(slug) ?? [])]) tell();
  };
}

/** Whether a read of `slug` is under way. */
export function reading(slug: string): boolean {
  return underWay.has(slug);
}

/** Call `tell` each time the last read of `slug` under way has ended; returns the unsubscribe. */
export function onReadsEnded(slug: string, tell: () => void): () => void {
  const told = waiting.get(slug) ?? new Set();
  waiting.set(slug, told);
  told.add(tell);
  return () => {
    told.delete(tell);
    if (told.size === 0 && waiting.get(slug) === told) waiting.delete(slug);
  };
}

/** Forget every read under way: for the tests, whose servers may never answer. */
export function forgetReads(): void {
  underWay.clear();
  waiting.clear();
}
