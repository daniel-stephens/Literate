// The Feedback button (H12-5b): in the header of every page for a logged-in person, it opens a
// small dialog that sends a comment, its kind, the page's path and the open project to
// POST /api/feedback. The server saves it with the logged-in user; admins read it in /admin/.
// Keyboard: focus moves into the dialog, Escape closes it, and focus goes back to the button.
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, type FeedbackIn } from "./api";

/** The longest comment the server takes (after trimming). */
export const MAX_FEEDBACK = 5000;

const KINDS: { value: FeedbackIn["kind"]; label: string }[] = [
  { value: "problem", label: "Something is wrong" },
  { value: "idea", label: "An idea" },
  { value: "other", label: "Something else" },
];

export default function FeedbackButton({ project }: { project: string }) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);

  const close = useCallback(() => {
    setOpen(false);
    button.current?.focus();
  }, []);

  return (
    <>
      <button
        ref={button}
        type="button"
        className="secondary"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        Feedback
      </button>
      {open && createPortal(<FeedbackDialog project={project} onClose={close} />, document.body)}
    </>
  );
}

function FeedbackDialog({
  project,
  onClose,
}: {
  project: string;
  onClose: () => void;
}) {
  const [kind, setKind] = useState<FeedbackIn["kind"]>("problem");
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const pressedOutside = useRef(false); // a selection dragged out of the dialog must not close it
  const trimmed = text.trim().length;

  useEffect(() => {
    box.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // no closing while a send is in progress: its answer (an error) must be seen
      if (event.key === "Escape" && !sending) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, sending]);

  async function send() {
    setSending(true);
    setError(null);
    try {
      await api.sendFeedback({
        kind,
        text,
        page: window.location.pathname,
        project,
      });
      setSent(true);
      setText("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setSending(false);
    }
  }

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        pressedOutside.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (pressedOutside.current && event.target === event.currentTarget && !sending) onClose();
      }}
    >
      <form
        className="modal"
        role="dialog"
        aria-modal="true"
        data-keys="own"
        aria-labelledby="feedback-title"
        onClick={(event) => event.stopPropagation()}
        onSubmit={(event) => {
          event.preventDefault();
          if (trimmed > 0 && trimmed <= MAX_FEEDBACK && !sending) void send();
        }}
      >
        <h2 id="feedback-title">Feedback</h2>
        <p className="hint">
          The people who run this server read it, with your name and the page
          you are on.
        </p>
        <fieldset className="feedback-kinds">
          <legend>What is it about?</legend>
          {KINDS.map((k) => (
            <label key={k.value}>
              <input
                type="radio"
                name="feedback-kind"
                value={k.value}
                checked={kind === k.value}
                onChange={() => setKind(k.value)}
              />{" "}
              {k.label}
            </label>
          ))}
        </fieldset>
        <label className="feedback-text">
          <span>Your comment</span>
          <textarea
            ref={box}
            rows={6}
            maxLength={MAX_FEEDBACK}
            value={text}
            readOnly={sending} // what is typed during a send would be cleared unsent
            aria-describedby="feedback-count"
            onChange={(event) => {
              setText(event.target.value);
              setSent(false);
            }}
          />
        </label>
        <p id="feedback-count" className="hint">
          {text.length} of {MAX_FEEDBACK} characters
        </p>
        {sent && <p role="status">Thanks, sent</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="modal-actions">
          <span className="spacer" />
          <button type="button" className="secondary" onClick={onClose} disabled={sending}>
            {sent ? "Close" : "Cancel"}
          </button>
          <button
            type="submit"
            disabled={sending || trimmed === 0 || trimmed > MAX_FEEDBACK}
          >
            {sending ? "Sending…" : "Send"}
          </button>
        </div>
      </form>
    </div>
  );
}
