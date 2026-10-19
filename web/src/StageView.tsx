// Screen 1 (SPEC §3.9): where the project is, its current draft, and the person's decisions.
// Approve and Send back exist only while the checkpoint awaits review, and always carry the
// person's id; the API (and behind it the stage machine) still decides.
import { useEffect, useState } from "react";
import { api, type Draft, type ProjectStatus } from "./api";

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

  useEffect(() => {
    let current = true; // ignore answers that arrive after the project changed
    api
      .status(slug)
      .then(async (loaded) => {
        const shown = await api.draft(slug, loaded.checkpoint);
        if (!current) return;
        setStatus(loaded);
        setDraft(shown);
        setError(null);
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
  const canDecide = awaiting && person.trim() !== "" && !busy;
  const checkpoint = status.checkpoint;

  return (
    <main>
      <h1>{status.name}</h1>
      <p>
        <span className="status" data-testid="position">
          {checkpoint} · {status.status.replace("_", " ")}
        </span>{" "}
        · protocol v{status.protocol_version} · {status.papers} papers · $
        {status.spent_usd.toFixed(4)}
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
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
  return (
    <section>
      {draft.note && <p>{draft.note}</p>}
      {draft.version == null ? (
        <p>Nothing drafted yet.</p>
      ) : (
        <>
          <h2>
            {draft.document === "protocol" ? "Protocol" : "Brief"} v{draft.version}
          </h2>
          <pre data-testid="draft">{draft.text}</pre>
        </>
      )}
    </section>
  );
}
