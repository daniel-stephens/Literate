// Whether a review's LLM connection is active: the server asks the provider for its models. Checks
// are shared and cached for a minute per (runtime, model, address), so moving between stages does
// not ask again; Test asks afresh. Views read the shared state and re-render when it changes.
import { useEffect, useState } from "react";
import { api, type LlmCheck, type ReviewConfig } from "../../api";

const TTL_MS = 60_000;
const EVENT = "literate:llm-check";
const results = new Map<string, { at: number; result: LlmCheck }>();
const errors = new Map<string, string>();
const inflight = new Set<string>();

function keyOf(runtime: string | null, model: string | null, baseUrl: string | null): string {
  return JSON.stringify([runtime ?? "", model ?? "", baseUrl ?? ""]);
}

function changed(key: string) {
  window.dispatchEvent(new CustomEvent(EVENT, { detail: key }));
}

/** Ask the server now; every view of the same connection sees the answer. */
export async function checkNow(runtime: string | null, model: string | null, baseUrl: string | null): Promise<LlmCheck> {
  const key = keyOf(runtime, model, baseUrl);
  inflight.add(key);
  changed(key);
  try {
    const result = await api.checkLlm(runtime, model, baseUrl);
    results.set(key, { at: Date.now(), result });
    errors.delete(key);
    return result;
  } catch (err) {
    errors.set(key, (err as Error).message);
    results.delete(key); // a newer failure wins over an older success
    throw err;
  } finally {
    inflight.delete(key);
    changed(key);
  }
}

export interface LlmStatus {
  /** null until the first check answers. */
  result: LlmCheck | null;
  checking: boolean;
  error: string | null;
  recheck: () => void;
}

/** The connection status of ``config`` (nothing is checked while the config loads). */
export function useLlmStatus(config: ReviewConfig | null): LlmStatus {
  const runtime = config?.runtime ?? null;
  const model = config?.model ?? null;
  const baseUrl = config?.base_url ?? null;
  const ready = config !== null;
  const key = keyOf(runtime, model, baseUrl);
  const [, setTick] = useState(0);

  useEffect(() => {
    const onChange = (event: Event) => {
      if ((event as CustomEvent<string>).detail === key) setTick((n) => n + 1);
    };
    window.addEventListener(EVENT, onChange);
    const cached = results.get(key);
    const fresh = cached !== undefined && Date.now() - cached.at < TTL_MS;
    if (ready && !fresh && !inflight.has(key)) checkNow(runtime, model, baseUrl).catch(() => {}); // shown via errors
    return () => window.removeEventListener(EVENT, onChange);
  }, [ready, key, runtime, model, baseUrl]);

  return {
    result: results.get(key)?.result ?? null,
    checking: inflight.has(key),
    error: errors.get(key) ?? null,
    recheck: () => {
      checkNow(runtime, model, baseUrl).catch(() => {});
    },
  };
}

/** Forget every check (tests). */
export function clearLlmChecks() {
  results.clear();
  errors.clear();
  inflight.clear();
}
