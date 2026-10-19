// Live updates: the API streams events.jsonl as server-sent events (one message per record, the
// event name is the record's `kind`). Components re-read through the API when a kind they show
// changes, so the UI never depends on the store's formats.
import { useEffect, useRef } from "react";
import { api } from "./api";

export function useProjectEvents(slug: string, onEvent: (kind: string) => void): void {
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  });

  useEffect(() => {
    // Only events recorded from now on: the components load the current state themselves.
    const source = new EventSource(`${api.eventsUrl(slug)}?new_only=true`);
    // Something may have been recorded between the components' first load and the stream's
    // start: re-read once the stream is open, then on every watched event.
    source.onopen = () => handler.current("open");
    source.onmessage = (event) => handler.current(event.type);
    const listener = (event: Event) => handler.current(event.type);
    for (const kind of WATCHED) source.addEventListener(kind, listener);
    return () => source.close();
  }, [slug]);
}

// SSE delivers named events only to listeners for that name.
export const WATCHED = [
  "stage.start_drafting",
  "stage.submit",
  "stage.approve",
  "stage.send_back",
  "stage.fail",
  "protocol.adopted",
  "protocol.edited",
  "brief.updated",
  "job.queued",
  "job.done",
  "job.failed",
  "agent.run",
];
