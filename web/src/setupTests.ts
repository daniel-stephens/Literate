import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

// jsdom has no EventSource: a stand-in that tests can drive with FakeEventSource.emit(kind).
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onopen: ((event: Event) => void) | null = null;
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
  }

  static open() {
    for (const source of FakeEventSource.instances.filter((s) => !s.closed)) {
      source.onopen?.(new Event("open"));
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
