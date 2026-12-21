// What the scoping agent has understood in the interview (H1-8), shown on the Scoping page until a
// protocol is drafted, so the person can check it before asking for the draft. Each line can quote
// the person's own words from the chat, and the person can change, add or remove a line here: the
// agent keeps a line the person wrote as they wrote it.
import { useEffect, useState } from "react";
import { api, type Understood } from "./api";

interface Props {
  slug: string;
  revision: number;
  /** Who is editing; editing needs a name. */
  person: string;
}

/** A line being edited: its label ("" for a new line until named) and value; `adding` for a new one. */
type Editing = { label: string; value: string; adding: boolean };

export default function Understanding({ slug, revision, person }: Props) {
  const [items, setItems] = useState<Understood[]>([]);
  const [ready, setReady] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = person.trim() !== "";

  useEffect(() => {
    let current = true;
    api
      .understanding(slug)
      .then((data) => {
        if (!current) return;
        setItems(Array.isArray(data?.understanding) ? data.understanding : []);
        setReady(data?.ready === true);
      })
      .catch(() => {
        if (current) setItems([]); // an older server without the interview shows nothing
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  async function save(label: string, value: string) {
    if (saving || label.trim() === "") return;
    setSaving(true);
    setError(null);
    try {
      const saved = await api.editUnderstanding(slug, person, label.trim(), value.trim());
      setItems(saved.understanding);
      setEditing(null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function editor(at: Editing) {
    return (
      <form
        className="understood-edit"
        onSubmit={(e) => {
          e.preventDefault();
          void save(at.label, at.value);
        }}
      >
        {at.adding && (
          <input
            aria-label="Label"
            placeholder="Label, such as Years"
            value={at.label}
            autoFocus
            onChange={(e) => setEditing({ ...at, label: e.target.value })}
          />
        )}
        <textarea
          aria-label={at.adding ? "Value" : `Change ${at.label}`}
          value={at.value}
          autoFocus={!at.adding}
          onChange={(e) => setEditing({ ...at, value: e.target.value })}
        />
        <span className="understood-actions">
          {!at.adding && (
            <button type="button" className="link danger" disabled={saving} onClick={() => void save(at.label, "")}>
              Remove
            </button>
          )}
          <button type="button" className="secondary small" onClick={() => setEditing(null)}>
            Cancel
          </button>
          <button type="submit" className="small" disabled={saving || at.label.trim() === "" || at.value.trim() === ""}>
            Save
          </button>
        </span>
      </form>
    );
  }

  if (items.length === 0) return null;
  return (
    <section className="understanding" aria-labelledby="understanding-title">
      <h2 id="understanding-title">What the agent understood so far</h2>
      <dl>
        {items.map((item, i) => (
          <div key={`${item.label}-${i}`}>
            <dt>
              {item.label}
              {named && editing === null && (
                <button
                  type="button"
                  className="link understood-edit-link"
                  aria-label={`Edit ${item.label}`}
                  onClick={() => setEditing({ label: item.label, value: item.value, adding: false })}
                >
                  Edit
                </button>
              )}
            </dt>
            <dd>
              {editing !== null && !editing.adding && editing.label === item.label ? (
                editor(editing)
              ) : (
                <>
                  <span>{item.value}</span>
                  {item.edited ? (
                    <span className="said">
                      <cite>You wrote this</cite>
                    </span>
                  ) : (
                    item.quote && (
                      <blockquote className="said">
                        “{item.quote}”<cite>In the chat</cite>
                      </blockquote>
                    )
                  )}
                </>
              )}
            </dd>
          </div>
        ))}
      </dl>
      {editing?.adding ? (
        editor(editing)
      ) : (
        named &&
        editing === null && (
          <button type="button" className="link" onClick={() => setEditing({ label: "", value: "", adding: true })}>
            + Add a line
          </button>
        )
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <p className={ready ? "understanding-next ready" : "understanding-next"}>
        {ready
          ? "The agent has what it needs. Use Draft the protocol in the chat, or keep adding detail."
          : "Not right? Edit a line here, or say so in the chat. When it is, use Draft the protocol."}
      </p>
    </section>
  );
}
