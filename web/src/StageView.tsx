// Screen 1 (SPEC §3.9): where the project is, its current draft, and the person's decisions.
// Approve and Send back exist only while the checkpoint awaits review, and always carry the
// person's id; the API (and behind it the stage machine) still decides.
import { useEffect, useState } from "react";
import { api, type Draft, type ProjectStatus } from "./api";
import { useProjectEvents } from "./events";

const POLL_MS = 1000;
const POLL_FAILURES = 5; // consecutive failed polls before the job is given up on
const RUNNABLE = new Set(["scoping"]); // checkpoints whose agent the API can run today

interface Props {
  slug: string;
  person: string;
}

export default function StageView({ slug, person }: Props) {
  const [status, setStatus] = useState<ProjectStatus | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0); // bump to reload after an action
  const [request, setRequest] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [runError, setRunError] = useState<string | null>(null); // kept across reloads

  // anything recorded by the agent, the CLI or another tab reloads the view
  useProjectEvents(slug, () => setRevision((n) => n + 1));

  useEffect(() => {
    if (jobId === null) return;
    let failures = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    // one poll at a time: the next is scheduled only when the previous answer is in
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
          setJobId(null);
          const result = job.result;
          if (job.state === "failed") setRunError(job.error ?? "the run failed");
          else if (result && !result.ok) setRunError(`The scoping agent failed: ${result.reason}`);
          setRevision((n) => n + 1);
        })
        .catch((err: Error) => {
          if (stopped) return;
          failures += 1; // a network blip must not lose track of a run that is still going
          if (failures < POLL_FAILURES) {
            timer = setTimeout(poll, POLL_MS);
            return;
          }
          setJobId(null);
          setRunError(`Lost track of the run: ${err.message}`);
        });
    };
    timer = setTimeout(poll, POLL_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [slug, jobId]);

  useEffect(() => {
    let current = true; // ignore answers that arrive after the project changed
    api
      .status(slug)
      .then(async (loaded) => {
        const shown = await api.draft(slug, loaded.checkpoint);
        if (!current) return;
        setStatus(loaded);
        setDraft(shown);
        setError(null); // a load that works clears a load that failed; a run's failure stays
        if (loaded.checkpoint !== "scoping" || loaded.status !== "awaiting_review") {
          setEditing(null); // nothing left to edit: the draft is no longer under review
        }
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  async function act(action: () => Promise<unknown>, after?: () => void) {
    setBusy(true);
    try {
      await action();
      after?.();
      setError(null);
      setRevision((n) => n + 1);
    } catch (err) {
      setError((err as Error).message); // the API's own message
    } finally {
      setBusy(false);
    }
  }

  if (status === null) {
    return <main>{error ? <p className="error">{error}</p> : <p>Loading…</p>}</main>;
  }
  const awaiting = status.status === "awaiting_review";
  const canRun =
    RUNNABLE.has(status.checkpoint) &&
    !["awaiting_review", "approved"].includes(status.status) &&
    jobId === null &&
    !busy;
  const canDecide = awaiting && person.trim() !== "" && !busy;
  const checkpoint = status.checkpoint;

  return (
    <main>
      <h1>{status.name}</h1>
      <p>
        <span className="status" data-testid="position">
          {checkpoint} · {status.status.replaceAll("_", " ")}
        </span>{" "}
        · protocol v{status.protocol_version} · {status.papers} papers · $
        {status.spent_usd.toFixed(4)}
      </p>
      {(error ?? runError) && (
        <p className="error" role="alert">
          {error ?? runError}
        </p>
      )}
      {awaiting && person.trim() === "" && (
        <p className="error">Enter your name above to approve or send back.</p>
      )}

      {status.send_back_notes.length > 0 && (
        <section>
          <h2>Notes sent back</h2>
          <ul>
            {status.send_back_notes.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </section>
      )}

      <DraftPanel draft={draft} />

      {jobId !== null && <p data-testid="running">The {checkpoint} agent is drafting…</p>}
      {canRun && (
        <div className="actions">
          <input
            aria-label="Request for the agent"
            placeholder="Anything the agent should know (optional)"
            value={request}
            onChange={(e) => setRequest(e.target.value)}
          />
          <button
            onClick={() =>
              void act(
                async () => {
                  setRunError(null);
                  setJobId((await api.runScoping(slug, request)).job_id);
                },
                () => setRequest(""),
              )
            }
          >
            Run {checkpoint} agent
          </button>
        </div>
      )}

      {awaiting && (
        <div className="actions">
          <button
            disabled={!canDecide}
            onClick={() => void act(() => api.approve(slug, checkpoint, person.trim()))}
          >
            Approve {checkpoint}
          </button>
          <input
            aria-label="Note for the agent"
            placeholder="What should change?"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <button
            disabled={!canDecide || note.trim() === ""}
            onClick={() =>
              void act(
                () => api.sendBack(slug, checkpoint, person.trim(), note),
                () => setNote(""),
              )
            }
          >
            Send back
          </button>
          {checkpoint === "scoping" && editing === null && (
            <button disabled={!canDecide} onClick={() => setEditing(draft?.text ?? "")}>
              Edit protocol
            </button>
          )}
        </div>
      )}

      {editing !== null && (
        <section>
          <h2>Edit the protocol</h2>
          <textarea
            aria-label="Protocol YAML"
            value={editing}
            onChange={(e) => setEditing(e.target.value)}
          />
          <div className="actions">
            <button
              disabled={!canDecide}
              onClick={() =>
                void act(
                  () => api.editProtocol(slug, person.trim(), editing),
                  () => setEditing(null),
                )
              }
            >
              Save as new version
            </button>
            <button onClick={() => setEditing(null)}>Cancel</button>
          </div>
        </section>
      )}
    </main>
  );
}

function DraftPanel({ draft }: { draft: Draft | null }) {
  if (draft === null) return null;
  if (draft.settings) {
    return (
      <section>
        <h2>Project settings</h2>
        <dl>
          {Object.entries(draft.settings).map(([key, value]) => (
            <div key={key}>
              <dt>{key}</dt>
              <dd>{Array.isArray(value) ? value.join(", ") : String(value)}</dd>
            </div>
          ))}
        </dl>
      </section>
    );
  }
  const facts = Object.fromEntries(
    Object.entries(draft).filter(([key]) => !BASE_KEYS.has(key)),
  );
  return (
    <section>
      {draft.note && <p>{draft.note}</p>}
      {draft.version != null && draft.text != null ? (
        <>
          <h2>
            {DOCUMENT_LABELS[draft.document ?? "brief"] ?? "Draft"} v{draft.version}
          </h2>
          <pre data-testid="draft">{draft.text}</pre>
        </>
      ) : Object.keys(facts).length > 0 ? (
        <pre data-testid="facts">{JSON.stringify(facts, null, 2)}</pre>
      ) : (
        <p>Nothing drafted yet.</p>
      )}
    </section>
  );
}

const BASE_KEYS = new Set(["slug", "checkpoint", "note", "document", "version", "text"]);

const DOCUMENT_LABELS: Record<string, string> = {
  protocol: "Protocol",
  brief: "Brief",
  query_plan: "Query plan",
  snowball: "Snowball draft",
  report: "Report",
};
