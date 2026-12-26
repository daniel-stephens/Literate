// The data-fetching layer (H14-2a): one hook for "load this from the API and show it". It ignores
// an answer that is no longer wanted, keeps what is on screen while a reload runs, and reports a
// failure in the API's words. No library and no cache (decisions/694.md).
import { useCallback, useEffect, useRef, useState } from "react";
import { useProjectBursts } from "../events";
import { useLoadOrder } from "./useLoadOrder";

/** What a component gets from `useLoad`. */
export interface Loaded<T> {
  /** The latest answer for the current key; null until the first one arrives. */
  data: T | null;
  /** Why the latest load failed, in the API's words; null after a load that worked. */
  error: string | null;
  /** A load is running. During a reload `data` is still the previous answer. */
  loading: boolean;
  /** Load again, keeping `data` until the new answer arrives. */
  reload: () => void;
}

interface Answer<T> {
  key: string | null;
  revision: number | string | undefined;
  tick: number;
  data: T | null;
  error: string | null;
}

/**
 * Load with `load` and keep the answer. `key` says what is loaded (`"reports:demo"`): a new key
 * drops the data at once and loads again; a null key loads nothing. A changed `options.revision`
 * (a number or a string, compared by value) or a call to `reload` loads again and keeps the data on screen until the new answer arrives; a
 * reload that fails keeps the data and sets `error`. An answer is shown unless a later load has
 * answered already, even while a later load still runs (#887); one that arrives after the key
 * changed, or after the component is gone, is ignored. `load` may be a new function on every render: the
 * one of the latest render is called when a load starts.
 */
export function useLoad<T>(
  key: string | null,
  load: () => Promise<T>,
  options: { revision?: number | string } = {},
): Loaded<T> {
  const { revision } = options;
  const [tick, setTick] = useState(0);
  const [answer, setAnswer] = useState<Answer<T>>({ key: null, revision, tick, data: null, error: null });
  const latest = useRef(load);
  useEffect(() => {
    latest.current = load;
  });

  // an answer is shown unless a later load's has been, even while a later one runs (#887)
  const order = useLoadOrder();
  useEffect(() => {
    const { take } = order.start(key); // a new key, null included, drops the old key's loads
    if (key === null) return;
    new Promise<T>((resolve) => resolve(latest.current())).then(
      (data) => {
        if (take()) setAnswer({ key, revision, tick, data, error: null });
      },
      (err: unknown) => {
        if (!take()) return;
        const error = err instanceof Error ? err.message : String(err);
        setAnswer((old) => ({ key, revision, tick, data: old.key === key ? old.data : null, error }));
      },
    );
  }, [key, revision, tick, order]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  const mine = key !== null && answer.key === key; // the answer on hand is for this key
  const answered = mine && answer.revision === revision && answer.tick === tick;
  return {
    data: mine ? answer.data : null,
    error: mine ? answer.error : null,
    loading: key !== null && !answered,
    reload,
  };
}

/**
 * `useLoad` for something of one review (`name` says what, e.g. `"reports"`), loaded again, once
 * per burst of events (`useProjectBursts`, up to 1 s later), when the burst holds an event
 * `options.on` answers true for: one of the kinds in `WATCHED`
 * (`events.ts`), such as `"agent.run"` or `"stage.approve"`, or `"open"` when the stream
 * (re)connects. It listens on the review's one
 * shared stream (`events.ts`).
 */
export function useProjectLoad<T>(
  slug: string,
  name: string,
  load: () => Promise<T>,
  options: { revision?: number | string; on?: (kind: string) => boolean } = {},
): Loaded<T> {
  const loaded = useLoad(`${name}:${slug}`, load, options);
  const { on } = options;
  const { reload } = loaded;
  // once per burst of events, if any kind in it is one this load shows (H14-3c)
  useProjectBursts(slug, (kinds) => {
    if (on && kinds.some(on)) reload();
  });
  return loaded;
}
