// Amend the adopted protocol after scoping is approved (H1-11b, H1-11c): the person edits the
// protocol in force, says why, and it becomes the next adopted version. Records whose criteria or
// question did not change carry over; a change to an approved stage returns the review there.
import { useEffect, useState } from "react";
import { api, ApiError, type Amendment } from "../../api";
import ProtocolForm from "./ProtocolForm";
import { emptyProtocol, fromDraft } from "./protocolEdits";
import { stageLabel } from "../../stages";
import { useCanAct, READ_ONLY } from "../../access";
import { useLoadOrder } from "../../data/useLoadOrder";

interface Props {
  slug: string;
  person: string;
  /** The adopted protocol's YAML, the starting point of the edit. */
  text: string;
  /** The same protocol, structured (the view's `protocol` fact), for the form; absent when the
   * file could not be read, and the edit then opens as text. */
  protocol?: unknown;
  /** Bumped by the page when anything changed, to reload the amendments. */
  revision: number;
  /** The adopted version ``text`` is, sent with the amendment so a stale one is refused (#324). */
  version?: number | null;
  /** The page's last re-read of the adopted protocol failed: ``text`` may not be current. */
  checkFailed?: boolean;
  /** The server refused the amendment as made from a replaced version (409): the page reads the
   * adopted protocol again, so the edit shows as stale and can start again from it (#324). */
  onRefused?: () => void;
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

export default function AmendProtocol({ slug, person, text, protocol, revision, version, checkFailed, onRefused, onDone }: Props) {
  const [editing, setEditing] = useState(false);
  /** The adopted protocol the open edit started from: another amendment changes ``text``. */
  const [base, setBase] = useState<string | null>(null);
  /** Its version, sent with the amendment: the server refuses it if another is in force (#324). */
  const [baseVersion, setBaseVersion] = useState<number | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<Amendment[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const named = useCanAct(person);
  const loads = useLoadOrder();

  useEffect(() => {
    // a newer read does not drop this one, so a run's events cannot keep the history old (#903)
    const { seq, take } = loads.start(slug);
    api
      .amendments(slug)
      .then((loaded) => {
        if (!take()) return;
        setHistory(loaded.amendments);
        setLoadError(null);
      })
      .catch((err: Error) => {
        // "none" and "could not load" must look different; not while a later read may still answer
        if (seq === loads.started() && take()) setLoadError(err.message);
      });
  }, [slug, revision, loads]);

  // the protocol was amended elsewhere (another tab, the CLI) while this edit was open: saving
  // the old text would quietly undo that amendment
  // the server compares versions, so a text amended and then amended back is stale too
  const stale =
    editing && ((base !== null && base !== text) || (baseVersion != null && version != null && baseVersion !== version));
  const start = fromDraft(protocol);
  // a new key remounts the form, so "Start again" really starts from the current version
  const [opened, setOpened] = useState(0);

  function open() {
    setEditing(true);
    setBase(text);
    setBaseVersion(version ?? null);
    setError(null);
    setOpened((n) => n + 1);
  }

  async function save(edited: string) {
    if (!editing || stale) return;
    setBusy(true);
    setError(null);
    try {
      const amendment = await api.amend(slug, person.trim(), edited, reason.trim(), baseVersion);
      setEditing(false);
      setBase(null);
      setBaseVersion(null);
      setReason("");
      onDone(amendedMessage(amendment));
    } catch (err) {
      setError((err as Error).message); // the API's own message
      if (err instanceof ApiError && err.status === 409) onRefused?.(); // read the current version
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="amend" aria-label="Amend the protocol">
      {!editing ? (
        <div className="amend-head">
          <p>
            The protocol is adopted. You can still change it: an amendment, with your reason, becomes the next
            version.
          </p>
          <button
            type="button"
            className="secondary"
            disabled={!named}
            title={named ? undefined : READ_ONLY}
            onClick={open}
          >
            Amend the protocol
          </button>
        </div>
      ) : (
        <ProtocolForm
          key={opened}
          initial={start ?? emptyProtocol()}
          initialText={text}
          startAsText={start === null}
          title="Amend the protocol"
          saveLabel="Save amendment"
          disabled={busy || !named || stale || reason.trim() === ""}
          needsChange
          onSave={(edited) => void save(edited)}
          onCancel={() => {
            setEditing(false);
            setBase(null);
            setError(null);
          }}
        >
          <p className="hint">
            Screening stays where the criteria are unchanged, and answers where their question is unchanged. If you
            change criteria after Filter, or questions after Review, the review goes back there for your check.
          </p>
          <input
            aria-label="Reason for the amendment"
            placeholder="Why does the protocol change? (kept in the record)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
          {editing && checkFailed && !stale && (
            <p className="hint" role="status">
              Could not check the current version of the protocol just now. If it was amended meanwhile, saving is
              refused and you can start again from it.
            </p>
          )}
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
        </ProtocolForm>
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
