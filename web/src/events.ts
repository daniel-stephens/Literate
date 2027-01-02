// Live updates: the API streams the project's event log as server-sent events (one message per record, the
// event name is the record's `kind`). Components re-read through the API when a kind they show
// changes, so the UI never depends on the store's formats.
//
// A browser allows six HTTP/1.1 connections per host, and a stream holds one for as long as it is
// open. So a tab opens one stream per project however many components watch it, holds none while
// it is hidden, and replaces a stream that has gone quiet: the API pings every 15 s, and a stream
// whose server went away behind the dev proxy otherwise just hangs, queueing every later request
// behind it (#256).
import { useEffect, useRef } from "react";
import { api } from "./api";
import { onReadsEnded, reading } from "./data/reads";

/** No message or ping for this long: the stream is dead though not closed, so it is replaced. */
export const STALE_MS = 45_000;
/** First wait before reopening a stream the browser gave up on; doubles up to RETRY_MAX_MS. */
export const RETRY_MS = 2_000;
export const RETRY_MAX_MS = 30_000;

/** Told each event's kind and, for a named event, its record as the stream sent it (JSON). */
type Listener = (kind: string, data?: string) => void;

/** A burst of events told once: every kind in it, in the order they arrived. */
type BurstListener = (kinds: readonly string[]) => void;

/** Quiet this long after an event, a burst is over and its listeners are told (H14-3c). */
export const BURST_QUIET_MS = 250;
/** A burst that never goes quiet is still told this often, so a busy run keeps the page current. */
export const BURST_MAX_MS = 1_000;
/** A burst waits no longer than this for the reads under way: one that never ends must not stop
 * the page from being kept current. */
export const BURST_HOLD_MS = 30_000;

interface Hub {
  listeners: Set<Listener>;
  source: EventSource | null;
  stale: ReturnType<typeof setTimeout> | null;
  retry: ReturnType<typeof setTimeout> | null;
  wait: number;
}

const hubs = new Map<string, Hub>();

export function useProjectEvents(slug: string, onEvent: Listener): void {
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  });

  useEffect(() => {
    const listener: Listener = (...args) => handler.current(...args);
    return subscribe(slug, listener);
  }, [slug]);
}

/** {@link useProjectEvents} for a reader that only re-reads: a burst of events (an agent run
 * records several at once, and every open page re-read on each, H14-3c) is told once, after
 * {@link BURST_QUIET_MS} without another, or {@link BURST_MAX_MS} after the burst began, with
 * every kind in it. While reads of the review are still under way it waits for them, up to
 * {@link BURST_HOLD_MS}, and what is recorded meanwhile joins it: one refresh at a time, and at
 * most one waiting, however slow the server is (#986). All readers of a review are told together.
 * A person's own action re-reads by itself and is not delayed by this. */
export function useProjectBursts(slug: string, onBurst: BurstListener): void {
  const handler = useRef(onBurst);
  useEffect(() => {
    handler.current = onBurst;
  });

  useEffect(() => joinBursts(slug, (kinds) => handler.current(kinds)), [slug]);
}

/** The bursts of one review: its readers, each with the kinds it has not been told of. */
interface Bursts {
  readers: Map<BurstListener, string[]>;
  quiet: ReturnType<typeof setTimeout> | null;
  longest: ReturnType<typeof setTimeout> | null;
  /** The burst is over and waits for the reads under way; this ends the wait. */
  held: ReturnType<typeof setTimeout> | null;
  /** When the wait must end, on `Date.now()`'s clock; set when it starts. */
  until: number | null;
  leave: () => void;
}

const bursts = new Map<string, Bursts>();

function joinBursts(slug: string, reader: BurstListener): () => void {
  const mine = bursts.get(slug) ?? startBursts(slug);
  mine.readers.set(reader, []);
  return () => {
    mine.readers.delete(reader);
    if (mine.readers.size === 0) mine.leave();
  };
}

function startBursts(slug: string): Bursts {
  const clear = (...timers: (ReturnType<typeof setTimeout> | null)[]) => {
    for (const timer of timers) if (timer !== null) clearTimeout(timer);
  };
  const tell = () => {
    clear(mine.quiet, mine.longest, mine.held);
    mine.quiet = mine.longest = mine.held = mine.until = null;
    for (const [reader, kinds] of [...mine.readers]) {
      if (kinds.length === 0) continue;
      mine.readers.set(reader, []);
      reader(kinds);
    }
  };
  const over = () => {
    if (mine.held !== null) return; // already waiting: what came since goes with it
    if (!reading(encodeURIComponent(slug))) return tell();
    mine.until ??= Date.now() + BURST_HOLD_MS;
    mine.held = setTimeout(tell, Math.max(0, mine.until - Date.now()));
  };
  const unsubscribe = subscribe(slug, (kind) => {
    if (STEPS.includes(kind)) return; // an agent's step changes nothing a reader shows (#1068)
    for (const kinds of mine.readers.values()) kinds.push(kind);
    clear(mine.quiet);
    mine.quiet = setTimeout(over, BURST_QUIET_MS);
    mine.longest ??= setTimeout(over, BURST_MAX_MS);
  });
  const stopWaiting = onReadsEnded(encodeURIComponent(slug), () => {
    if (mine.held === null) return;
    // a read may be followed by another that needs its answer: look again once it has started
    clear(mine.held);
    mine.held = setTimeout(() => {
      mine.held = null;
      over();
    }, 0);
  });
  const mine: Bursts = {
    readers: new Map(),
    quiet: null,
    longest: null,
    held: null,
    until: null,
    leave: () => {
      unsubscribe();
      stopWaiting();
      clear(mine.quiet, mine.longest, mine.held);
      if (bursts.get(slug) === mine) bursts.delete(slug);
    },
  };
  bursts.set(slug, mine);
  return mine;
}

/** Watch `slug`'s events; returns the unsubscribe. The stream closes with the last listener. */
export function subscribe(slug: string, listener: Listener): () => void {
  let hub = hubs.get(slug);
  if (!hub) {
    hub = { listeners: new Set(), source: null, stale: null, retry: null, wait: RETRY_MS };
    hubs.set(slug, hub);
  }
  hub.listeners.add(listener);
  if (hub.listeners.size === 1) document.addEventListener("visibilitychange", onVisibility);
  sync(slug, hub);
  return () => {
    // a second call, or one after a new hub replaced this one, must not touch the new hub
    if (!hub.listeners.delete(listener) || hub.listeners.size > 0) return;
    close(hub);
    if (hubs.get(slug) === hub) hubs.delete(slug);
    if (hubs.size === 0) document.removeEventListener("visibilitychange", onVisibility);
  };
}

function onVisibility() {
  for (const [slug, hub] of hubs) sync(slug, hub);
}

/** Open the stream when someone watches a visible tab; close it otherwise. */
function sync(slug: string, hub: Hub) {
  const wanted = hub.listeners.size > 0 && document.visibilityState !== "hidden";
  if (wanted && !hub.source && !hub.retry) open(slug, hub);
  if (!wanted) close(hub);
}

function open(slug: string, hub: Hub) {
  // Only events recorded from now on: the components load the current state themselves.
  const source = new EventSource(`${api.eventsUrl(slug)}?new_only=true`);
  hub.source = source;
  const tell = (kind: string, data?: string) => {
    for (const listener of [...hub.listeners]) {
      if (data === undefined) listener(kind);
      else listener(kind, data);
    }
  };
  // Something may have been recorded while the stream was closed (a hidden tab, a reconnect):
  // re-read once it is open, then on every watched event.
  source.onopen = () => {
    hub.wait = RETRY_MS;
    alive(slug, hub);
    tell("open");
  };
  source.onmessage = (event) => {
    alive(slug, hub);
    tell(event.type);
  };
  source.onerror = () => {
    // CONNECTING: the browser is retrying by itself. CLOSED: it gave up (a proxy's 502, say).
    if (source.readyState === EventSource.CLOSED) {
      // EventSource hides the status: one ordinary request tells a 401 (the session ended) to the
      // log-in page (api.ts), which a stream retrying on its own never would
      api.status(slug).catch(() => undefined);
      reopenLater(slug, hub);
    }
  };
  const named = (event: Event) => {
    alive(slug, hub);
    tell(event.type, (event as MessageEvent).data as string | undefined);
  };
  for (const kind of [...WATCHED, ...STEPS]) source.addEventListener(kind, named);
  source.addEventListener("ping", () => alive(slug, hub));
  alive(slug, hub);
}

/** The stream showed a sign of life: restart the countdown to replacing it. */
function alive(slug: string, hub: Hub) {
  if (hub.stale) clearTimeout(hub.stale);
  hub.stale = setTimeout(() => {
    close(hub);
    sync(slug, hub);
  }, STALE_MS);
}

function reopenLater(slug: string, hub: Hub) {
  close(hub);
  const wait = hub.wait;
  hub.wait = Math.min(wait * 2, RETRY_MAX_MS);
  hub.retry = setTimeout(() => {
    hub.retry = null;
    sync(slug, hub);
  }, wait);
}

function close(hub: Hub) {
  hub.source?.close();
  hub.source = null;
  if (hub.stale) clearTimeout(hub.stale);
  if (hub.retry) clearTimeout(hub.retry);
  hub.stale = null;
  hub.retry = null;
}

/** The steps an agent records while it works, told to `useProjectEvents` listeners (the chat
 * shows them, #1068) but never a reason to re-read: they are not in a burst. */
export const STEPS = ["tool.call"];

// SSE delivers named events only to listeners for that name.
export const WATCHED = [
  "stage.start_drafting",
  "stage.submit",
  "stage.approve",
  "stage.send_back",
  "stage.fail",
  "protocol.adopted",
  "protocol.edited",
  "protocol.amended",
  "brief.updated",
  "job.queued",
  "job.done",
  "job.failed",
  "agent.run",
  "budget.warning",
];
