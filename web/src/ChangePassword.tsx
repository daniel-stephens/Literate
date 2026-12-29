// Change password (#994): in the header's account controls, it opens a small dialog that asks for
// the current password and the new one twice, and sends them to POST /api/auth/password. This
// session goes on; the person's other sessions are logged out. What a new password needs is the
// server's to say (Django's validators), in its own words.
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import Dialog from "./components/Dialog";

export default function ChangePasswordButton() {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  return (
    <>
      <button type="button" className="secondary" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        Change password
      </button>
      {open && createPortal(<ChangePasswordDialog onClose={close} />, document.body)}
    </>
  );
}

const MISMATCH = "The two new passwords are not the same.";

function ChangePasswordDialog({ onClose }: { onClose: () => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = useRef<HTMLInputElement>(null);
  const done = useRef<HTMLButtonElement>(null);

  useEffect(() => first.current?.focus(), []);
  useEffect(() => {
    if (saved) done.current?.focus(); // the fields, and the cursor in them, are gone
  }, [saved]);

  async function save() {
    if (next !== again) {
      setError(MISMATCH);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await api.changePassword(current, next);
      setSaved(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  if (saved) {
    return (
      <Dialog title="Change password" ownFocus onClose={onClose}>
        <p role="status">Your password is changed. You are still logged in here; anywhere else you were logged in, you are not.</p>
        <div className="modal-actions">
          <span className="spacer" />
          <button ref={done} type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </Dialog>
    );
  }
  return (
    // no closing while it is being saved: whether the password changed must be seen
    <Dialog
      title="Change password"
      busy={saving}
      ownFocus
      onClose={onClose}
      onSubmit={(event) => {
        event.preventDefault();
        if (!saving) void save();
      }}
    >
      <label className="password-field">
        Current password
        <input
          ref={first}
          type="password"
          autoComplete="current-password"
          required
          readOnly={saving}
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
        />
      </label>
      <label className="password-field">
        New password
        <input
          type="password"
          autoComplete="new-password"
          required
          readOnly={saving}
          aria-describedby="password-hint"
          value={next}
          onChange={(e) => setNext(e.target.value)}
        />
      </label>
      <p id="password-hint" className="hint">
        At least 12 characters, not a common password and not all numbers.
      </p>
      <label className="password-field">
        New password again
        <input
          type="password"
          autoComplete="new-password"
          required
          readOnly={saving}
          value={again}
          onChange={(e) => setAgain(e.target.value)}
        />
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="modal-actions">
        <span className="spacer" />
        <button type="button" className="secondary" onClick={onClose} disabled={saving}>
          Cancel
        </button>
        <button type="submit" disabled={saving}>
          {saving ? "Changing…" : "Change password"}
        </button>
      </div>
    </Dialog>
  );
}
