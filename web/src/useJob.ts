// Follow a background job on the server until it ends, one poll at a time.
import { useEffect, useRef } from "react";
import { api } from "./api";

const POLL_MS = 1000;
const POLL_FAILURES = 5;

/** Poll a job until it ends; ``done`` gets the failure message, or null when it went well. It gives
 * up after a few failed polls, unless ``keepTrying``: for a page that waits on the job to go on. */
export function useJob(slug: string, jobId: string | null, done: (message: string | null) => void, keepTrying = false) {
  const finish = useRef(done);
  useEffect(() => {
    finish.current = done;
  });
  useEffect(() => {
    if (jobId === null) return;
    let failures = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = () => {
      api
        .job(slug, jobId)
        .then((job) => {
          failures = 0;
          if (stopped) return;
          if (job.state === "running") {
            timer = setTimeout(poll, POLL_MS);
            return;
          }
          const result = job.result;
          if (job.state === "failed") finish.current(job.error ?? "the run failed");
          else if (result && result.ok === false) finish.current(`The run stopped: ${result.reason ?? result.stop_reason}`);
          else finish.current(null);
        })
        .catch((err: Error) => {
          if (stopped) return;
          failures += 1; // a network blip must not lose a run that is still going
          if (keepTrying || failures < POLL_FAILURES) timer = setTimeout(poll, POLL_MS);
          else finish.current(`Lost track of the run: ${err.message}`);
        });
    };
    timer = setTimeout(poll, POLL_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [slug, jobId, keepTrying]);
}
