// Go back to an earlier checkpoint (SPEC §3.2, H2-15): the review returns there and awaits the
// person's review again with what was approved; the steps after it run again once it is approved.
import { useState } from "react";
import { api } from "./api";
import { useCanAct } from "./access";

interface Props {
  slug: string;
  person: string;
  /** The earlier checkpoint, e.g. ``gather.upload``. */
  to: string;
  /** How the page names it, e.g. "Upload". */
  label: string;
  /** The review is back at ``to``: reload and say so. */
  onDone: (message: string) => void;
}

/** A small "Go back to …" control that asks once before it moves the review back. */
export default function GoBack({ slug, person, to, label, onDone }: Props) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);

  async function goBack() {
    setBusy(true);
    setError(null);
    try {
      await api.goBack(slug, person.trim(), to, note.trim());
      setOpen(false);
      onDone(`Back at ${label}. Change what you need, then approve it to go on.`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!open)
    return (
      <button type="button" className="link go-back" disabled={!named} onClick={() => setOpen(true)}>
        <span aria-hidden="true">↩</span> Go back to {label}
      </button>
    );
  return (
    <div className="go-back-confirm" role="group" aria-label={`Go back to ${label}`}>
      <p>
        The review returns to <strong>{label}</strong> for your check. The steps after it run again once you approve
        it; what they did stays in the review's record.
      </p>
      <input
        aria-label="Why (optional)"
        placeholder="Why? (optional, kept in the record)"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      <div className="decide">
        <button type="button" disabled={busy} onClick={() => void goBack()}>
          Go back to {label}
        </button>
        <button type="button" className="secondary" disabled={busy} onClick={() => setOpen(false)}>
          Cancel
        </button>
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
