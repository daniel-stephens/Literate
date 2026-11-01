// Amend the adopted protocol after scoping is approved (H1-11b, H1-11c): the person edits the
// protocol in force, says why, and it becomes the next adopted version. Records whose criteria or
// question did not change carry over; a change to an approved stage returns the review there.
import { useEffect, useState } from "react";
import { api, type Amendment } from "./api";
import { stageLabel } from "./stages";

interface Props {
  slug: string;
  person: string;
  /** The adopted protocol's YAML, the starting point of the edit. */
  text: string;
  /** Bumped by the page when anything changed, to reload the amendments. */
  revision: number;
  /** The amendment is saved: reload and say what happened. */
  onDone: (message: string) => void;
}

function changeWords(a: Amendment): string {
  const parts: string[] = [];
  if (a.changes.review_question) parts.push("review question");
  const items = [...(a.changes.research_questions ?? []), ...a.changes.criteria, ...a.changes.questions];
  if (items.length > 0) parts.push(items.map((c) => `${c.id} ${c.change}`).join(", "));
  if (a.changes.other) parts.push("other details");
  return parts.join("; ");
}

/** What the person is told after saving: the new version and where the review now is. */
export function amendedMessage(a: Amendment): string {
  const saved = `Protocol amended: now v${a.version}.`;
  if (a.went_back_to === null) return `${saved} Work on unchanged criteria and questions is kept.`;
  return `${saved} The change touches ${stageLabel(a.went_back_to)}, so the review is back there for your check; unchanged work is kept.`;
}

export default function AmendProtocol({ slug, person, text, revision, onDone }: Props) {
  const [editing, setEditing] = useState<string | null>(null);
  /** The adopted protocol the open edit started from: another amendment changes ``text``. */
  const [base, setBase] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<Amendment[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const named = person.trim() !== "";

  useEffect(() => {
    let current = true;
    api
      .amendments(slug)
      .then((loaded) => {
        if (!current) return;
        setHistory(loaded.amendments);
        setLoadError(null);
      })
      .catch((err: Error) => {
        if (current) setLoadError(err.message); // "none" and "could not load" must look different
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  // the protocol was amended elsewhere (another tab, the CLI) while this edit was open: saving
  // the old text would quietly undo that amendment
  const stale = editing !== null && base !== null && base !== text;

  function open() {
    setEditing(text);
    setBase(text);
    setError(null);
  }

  async function save() {
    if (editing === null || stale) return;
    setBusy(true);
    setError(null);
    try {
      const amendment = await api.amend(slug, person.trim(), editing, reason.trim());
      setEditing(null);
      setBase(null);
      setReason("");
      onDone(amendedMessage(amendment));
    } catch (err) {
      setError((err as Error).message); // the API's own message
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="amend" aria-label="Amend the protocol">
      {editing === null ? (
        <div className="amend-head">
          <p>
            The protocol is adopted. You can still change it: an amendment, with your reason, becomes the next
            version.
          </p>
          <button
            type="button"
            className="secondary"
            disabled={!named}
            title={named ? undefined : "Enter your name above first"}
            onClick={open}
          >
            Amend the protocol
          </button>
        </div>
      ) : (
        <div className="editor">
          <h2>Amend the protocol</h2>
          <p>
            Screening stays where the criteria are unchanged, and answers where their question is unchanged. If you
            change criteria after Filter, or questions after Review, the review goes back there for your check.
          </p>
          <textarea
            aria-label="Amended protocol YAML"
            value={editing}
            spellCheck={false}
            onChange={(e) => setEditing(e.target.value)}
          />
          <input
            aria-label="Reason for the amendment"
            placeholder="Why does the protocol change? (kept in the record)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          {stale && (
            <p className="error" role="alert">
              The protocol was amended while you were editing. Start again from the current version so that amendment
              is not undone; this replaces your edits, so copy anything you want to keep first.{" "}
              <button type="button" className="link" onClick={open}>
                Start again
              </button>
            </p>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="actions">
            <button
              type="button"
              disabled={busy || !named || stale || reason.trim() === "" || editing === base}
              onClick={() => void save()}
            >
              Save amendment
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                setEditing(null);
                setBase(null);
                setError(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
      {loadError && <p className="hint">Could not load the amendments: {loadError}</p>}
      {history.length > 0 && (
        <div className="amendments">
          <h3>Amendments</h3>
          <ol>
            {history.map((a) => (
              <li key={a.version}>
                <strong>
                  v{a.from_version} → v{a.version}
                </strong>{" "}
                by {a.by}: {a.reason}
                {changeWords(a) && <span className="hint"> ({changeWords(a)})</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}
