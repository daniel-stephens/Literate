import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { startRead } from "./data/reads";
import { BURST_HOLD_MS, BURST_MAX_MS, BURST_QUIET_MS, RETRY_MS, STALE_MS, subscribe, useProjectBursts } from "./events";
import { FakeEventSource } from "./setupTests";

let visibility: DocumentVisibilityState = "visible";

function show(state: DocumentVisibilityState) {
  visibility = state;
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("project event stream (#256)", () => {
  it("shares one stream per project and closes it with the last listener", () => {
    const a = vi.fn();
    const b = vi.fn();
    const stopA = subscribe("demo", a);
    const stopB = subscribe("demo", b);
    expect(FakeEventSource.live()).toHaveLength(1);
    expect(FakeEventSource.live()[0].url).toBe("/api/projects/demo/events?new_only=true");

    FakeEventSource.emit("stage.submit");
    expect(a).toHaveBeenCalledWith("stage.submit");
    expect(b).toHaveBeenCalledWith("stage.submit");

    stopA();
    expect(FakeEventSource.live()).toHaveLength(1);
    stopB();
    expect(FakeEventSource.live()).toHaveLength(0);

    stopB(); // a second call is harmless: it must not close the next stream for this project
    const again = subscribe("demo", vi.fn());
    stopB();
    const more = subscribe("demo", vi.fn()); // joins the same hub: no second stream
    expect(FakeEventSource.live()).toHaveLength(1);
    again();
    more();
    expect(FakeEventSource.live()).toHaveLength(0);

    const other = subscribe("other", vi.fn());
    expect(FakeEventSource.live().map((s) => s.url)).toEqual(["/api/projects/other/events?new_only=true"]);
    other();
  });

  it("holds no stream while the tab is hidden, and re-reads when it is shown", () => {
    const listener = vi.fn();
    const stop = subscribe("demo", listener);
    show("hidden");
    expect(FakeEventSource.live()).toHaveLength(0);

    show("visible");
    expect(FakeEventSource.live()).toHaveLength(1);
    FakeEventSource.open();
    expect(listener).toHaveBeenCalledWith("open");
    stop();
  });

  it("opens nothing for a tab that starts hidden", () => {
    visibility = "hidden";
    const stop = subscribe("demo", vi.fn());
    expect(FakeEventSource.instances).toHaveLength(0);
    stop();
  });

  it("replaces a stream that has gone quiet; pings keep it", () => {
    const stop = subscribe("demo", vi.fn());
    FakeEventSource.open();
    const first = FakeEventSource.live()[0];

    vi.advanceTimersByTime(STALE_MS - 1000);
    FakeEventSource.emit("ping");
    vi.advanceTimersByTime(STALE_MS - 1000);
    expect(first.closed).toBe(false); // the ping restarted the countdown

    vi.advanceTimersByTime(1000);
    expect(first.closed).toBe(true);
    expect(FakeEventSource.live()).toHaveLength(1); // a fresh stream took its place
    stop();
  });

  it("reopens a stream the browser gave up on, waiting longer each time", () => {
    const stop = subscribe("demo", vi.fn());
    FakeEventSource.fail();
    expect(FakeEventSource.live()).toHaveLength(0);
    vi.advanceTimersByTime(RETRY_MS);
    expect(FakeEventSource.live()).toHaveLength(1);

    FakeEventSource.fail();
    vi.advanceTimersByTime(RETRY_MS);
    expect(FakeEventSource.live()).toHaveLength(0); // the second wait is twice as long
    vi.advanceTimersByTime(RETRY_MS);
    expect(FakeEventSource.live()).toHaveLength(1);

    FakeEventSource.open(); // a stream that opens resets the wait
    FakeEventSource.fail();
    vi.advanceTimersByTime(RETRY_MS);
    expect(FakeEventSource.live()).toHaveLength(1);
    stop();
  });

  it("does not reopen while the browser retries by itself", () => {
    const stop = subscribe("demo", vi.fn());
    const source = FakeEventSource.live()[0];
    source.onerror?.(new Event("error")); // readyState still CONNECTING
    expect(source.closed).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(1);
    stop();
  });
});

describe("bursts of events told once (H14-3c)", () => {
  it("tells a burst once, with every kind, after it goes quiet, while each-event listeners hear each", () => {
    const each = vi.fn();
    const stop = subscribe("demo", each);
    const burst = vi.fn();
    const { unmount } = renderHook(() => useProjectBursts("demo", burst));
    for (const kind of ["job.queued", "agent.run", "stage.submit"]) FakeEventSource.emit(kind);
    expect(each).toHaveBeenCalledTimes(3);
    expect(burst).not.toHaveBeenCalled();
    vi.advanceTimersByTime(BURST_QUIET_MS - 1);
    expect(burst).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(burst).toHaveBeenCalledTimes(1);
    expect(burst).toHaveBeenCalledWith(["job.queued", "agent.run", "stage.submit"]);
    vi.advanceTimersByTime(BURST_MAX_MS * 2);
    expect(burst).toHaveBeenCalledTimes(1); // nothing more to tell
    unmount();
    stop();
  });

  it("still tells a burst that never goes quiet, every BURST_MAX_MS", () => {
    const burst = vi.fn();
    const { unmount } = renderHook(() => useProjectBursts("demo", burst));
    for (let elapsed = 0; elapsed < BURST_MAX_MS; elapsed += BURST_QUIET_MS / 2) {
      FakeEventSource.emit("agent.run");
      vi.advanceTimersByTime(BURST_QUIET_MS / 2);
    }
    expect(burst).toHaveBeenCalledTimes(1); // told at BURST_MAX_MS though events kept coming
    unmount();
  });

  it("tells nothing after it is gone", () => {
    const burst = vi.fn();
    const { unmount } = renderHook(() => useProjectBursts("demo", burst));
    FakeEventSource.emit("stage.submit");
    unmount();
    vi.advanceTimersByTime(BURST_MAX_MS);
    expect(burst).not.toHaveBeenCalled();
  });
});

describe("a burst waits for the reads under way (#986)", () => {
  function reader(slug = "demo") {
    const told = vi.fn();
    return { told, ...renderHook(() => useProjectBursts(slug, told)) };
  }

  it("is told when the last read ends, with all that came meanwhile, as one", () => {
    const { told, unmount } = reader();
    const ends = [startRead("demo"), startRead("demo")];
    for (const kind of ["agent.run", "stage.submit", "job.done"]) {
      FakeEventSource.emit(kind);
      vi.advanceTimersByTime(BURST_MAX_MS + BURST_QUIET_MS);
    }
    ends[0]();
    vi.advanceTimersByTime(0);
    expect(told).not.toHaveBeenCalled();
    ends[1]();
    vi.advanceTimersByTime(0);
    expect(told.mock.calls).toEqual([[["agent.run", "stage.submit", "job.done"]]]);
    vi.advanceTimersByTime(BURST_HOLD_MS);
    expect(told).toHaveBeenCalledTimes(1);
    unmount();
  });

  it("waits for a read that follows from the one that ended, and not for another review's", async () => {
    const { told, unmount } = reader();
    const other = startRead("other");
    const first = startRead("demo");
    FakeEventSource.emit("agent.run");
    vi.advanceTimersByTime(BURST_QUIET_MS);
    first();
    const second = startRead("demo"); // the status is in: its draft is asked for
    vi.advanceTimersByTime(0);
    expect(told).not.toHaveBeenCalled();
    second();
    vi.advanceTimersByTime(0);
    expect(told).toHaveBeenCalledTimes(1);
    other();
    unmount();
  });

  it("does not wait for ever for reads that do not end, or that never leave a gap", () => {
    const { told, unmount } = reader();
    let end = startRead("demo");
    FakeEventSource.emit("agent.run");
    vi.advanceTimersByTime(BURST_QUIET_MS);
    for (let waited = 0; waited < BURST_HOLD_MS - 1000; waited += 1000) {
      vi.advanceTimersByTime(1000);
      end();
      end = startRead("demo");
    }
    expect(told).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(told).toHaveBeenCalledTimes(1);
    end();
    unmount();
  });

  it("tells every reader of a review at once, so one's reads do not hold up another", () => {
    const a = reader();
    const b = reader();
    a.told.mockImplementation(() => void startRead("demo"));
    FakeEventSource.emit("agent.run");
    vi.advanceTimersByTime(BURST_QUIET_MS);
    expect(a.told).toHaveBeenCalledTimes(1);
    expect(b.told).toHaveBeenCalledTimes(1);
    a.unmount();
    b.unmount();
    expect(FakeEventSource.live()).toHaveLength(0);
  });

  it("tells nobody who left while it waited", () => {
    const { told, unmount } = reader();
    const end = startRead("demo");
    FakeEventSource.emit("agent.run");
    vi.advanceTimersByTime(BURST_QUIET_MS);
    unmount();
    end();
    vi.advanceTimersByTime(BURST_HOLD_MS);
    expect(told).not.toHaveBeenCalled();
  });
});
