// Which answers of overlapping loads to show (#887). Loads are numbered as they start; an answer is
// taken unless a later load has been taken already. A newer load starting does not drop a running
// one, so reloads that come faster than a load answers (a run's events, on a busy server) cannot
// keep old data on screen. Another scope (a new key or project), or leaving, drops every load.
import { useCallback, useEffect, useMemo, useRef } from "react";

/** One load: its number, and `take()`, true once if its answer is to be shown. */
export interface LoadTicket {
  seq: number;
  take: () => boolean;
}

interface Order {
  scope: unknown;
  started: number;
  shown: number;
}

/** `start(scope)` numbers a new load (another scope than the last drops the earlier loads);
 * `started()` is the number of the latest load started. The object is the same on every render. */
export function useLoadOrder(): { start: (scope: unknown) => LoadTicket; started: () => number } {
  const order = useRef<Order | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const start = useCallback((scope: unknown): LoadTicket => {
    if (order.current === null || order.current.scope !== scope) order.current = { scope, started: 0, shown: 0 };
    const mine = order.current;
    mine.started += 1;
    const seq = mine.started;
    const take = () => {
      if (!alive.current || order.current !== mine || seq <= mine.shown) return false;
      mine.shown = seq;
      return true;
    };
    return { seq, take };
  }, []);
  const started = useCallback(() => order.current?.started ?? 0, []);
  return useMemo(() => ({ start, started }), [start, started]);
}
