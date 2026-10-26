import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

// jsdom has no EventSource: a stand-in that tests can drive with FakeEventSource.emit(kind).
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

  static emit(kind: string) {
    for (const source of FakeEventSource.instances.filter((s) => !s.closed)) {
      for (const listener of source.listeners.get(kind) ?? []) listener(new Event(kind));
    }
  }
}

globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;

afterEach(() => {
  FakeEventSource.instances = [];
});
