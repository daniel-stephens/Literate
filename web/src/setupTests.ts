import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";
import { afterEach } from "vitest";
import { forgetReads } from "./data/reads";
import { forgetServerConfig } from "./data/serverConfig";

// what a findBy or a waitFor waits for: the pages' code comes on demand, which takes more than the
// usual second on a busy machine (#1013)
configure({ asyncUtilTimeout: 3000 });

// jsdom has no EventSource: a stand-in that tests can drive with FakeEventSource.emit(kind, data?).
export class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  readyState = FakeEventSource.CONNECTING;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  private listeners = new Map<string, ((event: Event) => void)[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(kind: string, listener: (event: Event) => void) {
    this.listeners.set(kind, [...(this.listeners.get(kind) ?? []), listener]);
  }

  close() {
    this.closed = true;
    this.readyState = FakeEventSource.CLOSED;
  }

  /** The open streams (the ones a test can still drive). */
  static live(): FakeEventSource[] {
    return FakeEventSource.instances.filter((s) => !s.closed);
  }

  static open() {
    for (const source of FakeEventSource.live()) {
      source.readyState = FakeEventSource.OPEN;
      source.onopen?.(new Event("open"));
    }
  }

  /** The browser gives up on every open stream (as after a proxy's 502). */
  static fail() {
    for (const source of FakeEventSource.live()) {
      source.readyState = FakeEventSource.CLOSED;
      source.onerror?.(new Event("error"));
    }
  }

  /** Send a named event to every open stream; ``data`` is its record, as the server's JSON. */
  static emit(kind: string, data?: string) {
    for (const source of FakeEventSource.instances.filter((s) => !s.closed)) {
      for (const listener of source.listeners.get(kind) ?? [])
        listener(data === undefined ? new Event(kind) : new MessageEvent(kind, { data }));
    }
  }
}

globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;

afterEach(() => {
  FakeEventSource.instances = [];
  forgetReads();
  forgetServerConfig(); // each test's server answers for itself
});
