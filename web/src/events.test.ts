import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RETRY_MS, STALE_MS, subscribe } from "./events";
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
