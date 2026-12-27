// What the scoping agent has understood in the interview (H1-8), shown on the Scoping page until a
// protocol is drafted, so the person can check it before asking for the draft. Each line can show
// the person's own words it rests on, and the person can change, add or remove a line (H9-1d):
// the agent then keeps it as they wrote it.
import { useContext, useState } from "react";
import "./Understanding.css";
import { CanWrite, Held, Refused } from "../../access";
import { api, type Understood } from "../../api";
import { useLoad } from "../../data/useLoad";

/** The most lines the summary holds, as the server and the agent's output allow. */
const MOST_LINES = 12;

interface Props {
  slug: string;
  revision: number;
  /** Who edits a line; with no name (or a read-only role) the summary is only shown. */
  person?: string;
}

export default function Understanding({ slug, revision, person = "" }: Props) {
  const loaded = useLoad(`understanding:${slug}`, () => api.understanding(slug), { revision });
  // what a save answered, shown until the chat moves on (a new revision): the agent's next turn
  // rewrites the summary
  const [saved, setSaved] = useState<{ revision: number; items: Understood[] } | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // a line's label, or "" for a new line
  const [label, setLabel] = useState("");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canWrite = useContext(CanWrite);
  const held = useContext(Held); // a running job: the server refuses a save until it ends
  const refused = useContext(Refused);
  const by = person.trim();
  const editable = canWrite && by !== "";

  const read = Array.isArray(loaded.data?.understanding) ? loaded.data.understanding : [];
  const mine = saved !== null && saved.revision === revision;
  const items = mine ? saved.items : read;
  // the form of a line the agent has since dropped or renamed is closed, not left without a place
  const shown = editing && !items.some((item) => item.label === editing) ? null : editing;
  const taken = items.some((item) => item.label.toLowerCase() === label.trim().toLowerCase());
  const cancel = () => {
    setEditing(null);
    setError(null);
  };
  const ready = loaded.data?.ready === true;

  function open(line: Understood | null) {
    setEditing(line ? line.label : "");
    setLabel(line ? line.label : "");
    setValue(line ? line.value : "");
    setError(null);
  }

  async function save(lineLabel: string, lineValue: string) {
    setBusy(true);
    setError(null);
    try {
      const answer = await api.editUnderstanding(slug, by, lineLabel, lineValue);
      setSaved({ revision, items: answer.understanding });
      setEditing(null);
      loaded.reload();
    } catch (err) {
      setError((err as Error).message); // what was typed stays in the form
      refused(err);
    } finally {
      setBusy(false);
    }
  }

  // before the interview, or an older server without it; a summary the person emptied stays, to add to
  if (items.length === 0 && !mine) return null;
  return (
    <section className="understanding" aria-labelledby="understanding-title">
      <h2 id="understanding-title">What the agent understood so far</h2>
      <dl>
        {items.map((item, i) => (
          <div key={`${item.label}-${i}`}>
            <dt>{item.label}</dt>
            <dd>
              {shown === item.label ? (
                <form
                  className="understanding-form"
                  aria-label={`Change ${item.label}`}
                  onSubmit={(event) => {
                    event.preventDefault();
                    void save(item.label, value);
                  }}
                >
                  <input aria-label={item.label} value={value} maxLength={400} autoFocus onChange={(e) => setValue(e.target.value)} />
                  <button type="submit" className="small" disabled={busy || held !== null || value.trim() === ""}>
                    Save
                  </button>
                  <button type="button" className="secondary small" disabled={busy} onClick={cancel}>
                    Cancel
                  </button>
                </form>
              ) : (
                <>
                  <span>{item.value}</span>
                  {item.edited && <span className="understanding-yours"> You wrote this</span>}
                  {item.quote && <span className="understanding-quote">You said: “{item.quote}”</span>}
                  {editable && shown === null && (
                    <span className="understanding-actions">
                      <button type="button" className="link" aria-label={`Edit ${item.label}`} onClick={() => open(item)}>
                        Edit
                      </button>
                      <button
                        type="button"
                        className="link"
                        aria-label={`Remove ${item.label}`}
                        disabled={busy || held !== null}
                        title={held ?? undefined}
                        onClick={() => void save(item.label, "")}
                      >
                        Remove
                      </button>
                    </span>
                  )}
                </>
              )}
            </dd>
          </div>
        ))}
      </dl>
      {shown === "" && (
        <form
          className="understanding-form"
          aria-label="Add a line"
          onSubmit={(event) => {
            event.preventDefault();
            void save(label, value);
          }}
        >
          <input aria-label="What it is about" placeholder="Years" value={label} maxLength={60} autoFocus onChange={(e) => setLabel(e.target.value)} />
          <input aria-label="What you want" placeholder="2020 to date" value={value} maxLength={400} onChange={(e) => setValue(e.target.value)} />
          <button type="submit" className="small" disabled={busy || held !== null || label.trim() === "" || value.trim() === "" || taken}>
            Add
          </button>
          <button type="button" className="secondary small" disabled={busy} onClick={cancel}>
            Cancel
          </button>
        </form>
      )}
      {editable && shown === null && items.length < MOST_LINES && (
        <button type="button" className="link" onClick={() => open(null)}>
          Add a line
        </button>
      )}
      {shown === "" && taken && <p className="hint">The summary already has a line “{label.trim()}”. Edit that line instead.</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <p className={ready ? "understanding-next ready" : "understanding-next"}>
        {ready
          ? "The agent has what it needs. Use Draft the protocol in the chat, or keep adding detail."
          : editable
            ? "Not right? Change a line here, or say so in the chat. When it is, use Draft the protocol."
            : "Not right? Say so in the chat. When it is, use Draft the protocol."}
      </p>
    </section>
  );
}
