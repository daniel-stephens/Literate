import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useLoad, useProjectLoad } from "./useLoad";
import { BURST_QUIET_MS } from "../events";

/** A load whose answers the test gives one at a time, in any order. */
function held<T>() {
  const waiting: { resolve: (value: T) => void; reject: (reason: Error) => void }[] = [];
  const load = vi.fn(() => new Promise<T>((resolve, reject) => waiting.push({ resolve, reject })));
  return { load, waiting };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useLoad (H14-2a)", () => {
  it("gives the data once it arrives, with loading until then", async () => {
    const { load, waiting } = held<string>();
    const { result } = renderHook(() => useLoad("a", load));
    expect(result.current).toMatchObject({ data: null, error: null, loading: true });
    await act(async () => waiting[0].resolve("first"));
    expect(result.current).toMatchObject({ data: "first", error: null, loading: false });
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("gives the API's message when the load fails, and clears it after a load that works", async () => {
    const { load, waiting } = held<string>();
    const { result } = renderHook(() => useLoad("a", load));
    await act(async () => waiting[0].reject(new Error("the server said no")));
    expect(result.current).toMatchObject({ data: null, error: "the server said no", loading: false });
    act(() => result.current.reload());
    await act(async () => waiting[1].resolve("now"));
    expect(result.current).toMatchObject({ data: "now", error: null, loading: false });
  });

  it("drops the data at once when the key changes and ignores the old key's late answer", async () => {
    const { load, waiting } = held<string>();
    const { result, rerender } = renderHook(({ key }) => useLoad(key, load), { initialProps: { key: "a" } });
    await act(async () => waiting[0].resolve("for a"));
    act(() => result.current.reload()); // a second load for "a", still running when the key changes
    rerender({ key: "b" });
    expect(result.current).toMatchObject({ data: null, error: null, loading: true });
    await act(async () => waiting[1].resolve("late, for a"));
    expect(result.current).toMatchObject({ data: null, loading: true });
    await act(async () => waiting[2].resolve("for b"));
    expect(result.current).toMatchObject({ data: "for b", loading: false });
  });

  it("ignores the old key's answer when it arrives after the new key has answered", async () => {
    const { load, waiting } = held<string>();
    const { result, rerender } = renderHook(({ key }) => useLoad(key, load), { initialProps: { key: "a" } });
    rerender({ key: "b" });
    await act(async () => waiting[1].resolve("for b"));
    await act(async () => waiting[0].resolve("late, for a"));
    expect(result.current).toMatchObject({ data: "for b", error: null, loading: false });
  });

  it("ignores the first of two reloads when it answers after the second", async () => {
    const { load, waiting } = held<string>();
    const { result } = renderHook(() => useLoad("a", load));
    await act(async () => waiting[0].resolve("one"));
    act(() => result.current.reload());
    act(() => result.current.reload());
    await act(async () => waiting[2].resolve("newest"));
    expect(result.current).toMatchObject({ data: "newest", loading: false });
    await act(async () => waiting[1].resolve("older"));
    expect(result.current).toMatchObject({ data: "newest", error: null, loading: false });
  });

  it("shows a reload's answer that arrives while a later reload still runs (#887)", async () => {
    const { load, waiting } = held<string>();
    const { result, rerender } = renderHook(({ revision }) => useLoad("a", load, { revision }), {
      initialProps: { revision: 0 },
    });
    await act(async () => waiting[0].resolve("before the run"));
    rerender({ revision: 1 }); // an event
    rerender({ revision: 2 }); // the next one, before the first reload answers
    await act(async () => waiting[1].resolve("after the run"));
    // before #887 this answer was dropped when the second reload started
    expect(result.current).toMatchObject({ data: "after the run", loading: true });
    await act(async () => waiting[2].resolve("later still"));
    expect(result.current).toMatchObject({ data: "later still", loading: false });
  });

  it("ignores an answer that arrives after the component is gone", async () => {
    const { load, waiting } = held<string>();
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const { result, unmount } = renderHook(() => useLoad("a", load));
    unmount();
    await act(async () => waiting[0].resolve("too late"));
    expect(result.current.data).toBeNull();
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });

  it("keeps the data on screen during a reload, by reload() and by a changed revision", async () => {
    const { load, waiting } = held<string>();
    const { result, rerender } = renderHook(({ revision }) => useLoad("a", load, { revision }), {
      initialProps: { revision: 0 },
    });
    await act(async () => waiting[0].resolve("one"));
    act(() => result.current.reload());
    expect(result.current).toMatchObject({ data: "one", loading: true });
    await act(async () => waiting[1].resolve("two"));
    expect(result.current).toMatchObject({ data: "two", loading: false });
    rerender({ revision: 1 });
    expect(result.current).toMatchObject({ data: "two", loading: true });
    await act(async () => waiting[2].resolve("three"));
    expect(result.current).toMatchObject({ data: "three", loading: false });
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("keeps the data and sets the error when a reload fails", async () => {
    const { load, waiting } = held<string>();
    const { result } = renderHook(() => useLoad("a", load));
    await act(async () => waiting[0].resolve("kept"));
    act(() => result.current.reload());
    await act(async () => waiting[1].reject(new Error("offline")));
    expect(result.current).toMatchObject({ data: "kept", error: "offline", loading: false });
  });

  it("loads nothing for a null key, and starts when a key is given", async () => {
    const { load, waiting } = held<string>();
    const { result, rerender } = renderHook(({ key }: { key: string | null }) => useLoad(key, load), {
      initialProps: { key: null as string | null },
    });
    expect(result.current).toMatchObject({ data: null, error: null, loading: false });
    expect(load).not.toHaveBeenCalled();
    rerender({ key: "a" });
    await act(async () => waiting[0].resolve("for a"));
    expect(result.current.data).toBe("for a");
    rerender({ key: null });
    expect(result.current).toMatchObject({ data: null, error: null, loading: false });
  });

  it("calls the load function of the latest render, and reports one that throws", async () => {
    const first = vi.fn(async () => "first");
    const second = vi.fn(async (): Promise<string> => {
      throw new Error("second failed");
    });
    const { result, rerender } = renderHook(({ load }) => useLoad("a", load), { initialProps: { load: first } });
    await waitFor(() => expect(result.current.data).toBe("first"));
    rerender({ load: second });
    expect(second).not.toHaveBeenCalled(); // a new function alone is not a reason to load
    act(() => result.current.reload());
    await waitFor(() => expect(result.current.error).toBe("second failed"));
    expect(result.current.data).toBe("first");
  });
});

/** The review's event stream, with a way to send an event of a kind. */
class FakeEventSource {
  static sources: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  private listeners = new Map<string, ((event: Event) => void)[]>();
  constructor(public url: string) {
    FakeEventSource.sources.push(this);
  }
  addEventListener(kind: string, listener: (event: Event) => void) {
    this.listeners.set(kind, [...(this.listeners.get(kind) ?? []), listener]);
  }
  close() {}
  emit(kind: string) {
    for (const listener of this.listeners.get(kind) ?? []) listener(new MessageEvent(kind));
  }
}

describe("useProjectLoad (H14-2a)", () => {
  it("reloads on the events the caller asks for, on the review's stream, and not on others", async () => {
    FakeEventSource.sources = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    let n = 0;
    const load = vi.fn(async () => `answer ${++n}`);
    const { result } = renderHook(() =>
      useProjectLoad("demo", "reports", load, { on: (kind) => kind === "stage.approve" }),
    );
    await waitFor(() => expect(result.current.data).toBe("answer 1"));
    expect(FakeEventSource.sources).toHaveLength(1);
    expect(FakeEventSource.sources[0].url).toContain("/projects/demo/events");
    const past = () => act(() => new Promise((resolve) => setTimeout(resolve, BURST_QUIET_MS + 100)));
    act(() => FakeEventSource.sources[0].emit("agent.run")); // a burst of only kinds not asked for
    await past();
    expect(load).toHaveBeenCalledTimes(1);
    // a burst of kinds asked for and not, several asked for: one reload (H14-3c)
    for (const kind of ["agent.run", "stage.approve", "job.done", "stage.approve"]) {
      act(() => FakeEventSource.sources[0].emit(kind));
      await act(async () => {}); // each event drawn on its own, as the stream delivers them
    }
    await waitFor(() => expect(result.current.data).toBe("answer 2"));
    await past();
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("never reloads for an agent's step, even when asked for every kind (#1067)", async () => {
    FakeEventSource.sources = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    const load = vi.fn(async () => "x");
    const { result } = renderHook(() => useProjectLoad("demo", "steps", load, { on: () => true }));
    await waitFor(() => expect(result.current.data).toBe("x"));
    act(() => FakeEventSource.sources[0].emit("tool.call"));
    await act(() => new Promise((resolve) => setTimeout(resolve, BURST_QUIET_MS + 100)));
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("loads a different review's data under its own key", async () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    const load = vi.fn(async () => "x");
    const { result, rerender } = renderHook(({ slug }) => useProjectLoad(slug, "reports", load), {
      initialProps: { slug: "demo" },
    });
    await waitFor(() => expect(result.current.data).toBe("x"));
    rerender({ slug: "other" });
    expect(result.current).toMatchObject({ data: null, loading: true });
    await waitFor(() => expect(result.current.data).toBe("x"));
    expect(load).toHaveBeenCalledTimes(2);
  });
});
