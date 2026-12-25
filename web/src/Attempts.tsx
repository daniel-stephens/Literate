// Attempts (H13-4b, SPEC §7 H13-4): a person branches the open review into a separate attempt to
// try other queries, criteria or questions, sees the family (the original and every attempt, nested
// under the one it came from), and moves between them; the original is never changed by an attempt.
// The "Attempts" button sits beside the review's name in the header and opens a dialog. A read-only
// member sees the family but cannot start one (the server refuses it anyway, 403).
// Keyboard: focus moves into the dialog, Escape closes it, and focus goes back to the button.
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { api, type AttemptEntry, type ProjectStatus } from "./api";
import { useLoad } from "./data/useLoad";
import { stageLabel, stageOf, STATUS_WORDS } from "./stages";

/** "attempt of <original>, from event N": said wherever an attempt's name is shown. */
export function AttemptOf({ of, name }: { of: { slug: string; point: number }; name?: string | null }) {
  return (
    <span className="attempt-of">
      attempt of {name || of.slug}, from event {of.point}
    </span>
  );
}

/** The project list in family order: each attempt right after the project it came from, with its
 * depth. An attempt whose original is not listed (the caller is not on it) stands at the top. */
export function familyOrder(projects: string[], attemptOf: Record<string, string>): { slug: string; depth: number }[] {
  const listed = new Set(projects);
  const children = new Map<string, string[]>();
  const tops: string[] = [];
  for (const slug of projects) {
    const parent = attemptOf[slug];
    if (parent && parent !== slug && listed.has(parent)) children.set(parent, [...(children.get(parent) ?? []), slug]);
    else tops.push(slug);
  }
  const out: { slug: string; depth: number }[] = [];
  const seen = new Set<string>();
  const walk = (slug: string, depth: number) => {
    if (seen.has(slug)) return;
    seen.add(slug);
    out.push({ slug, depth });
    for (const child of children.get(slug) ?? []) walk(child, depth + 1);
  };
  for (const slug of tops) walk(slug, 0);
  for (const slug of projects) walk(slug, 0); // never drop one, whatever the map says
  return out;
}

interface Props {
  slug: string;
  person: string;
  /** The statuses the project list loaded: the open one's role and origin, and its original's name. */
  statuses: Record<string, ProjectStatus | null>;
  /** The open project's role as its page reported it, used until or unless its status loads. */
  role?: string;
  onOpen: (slug: string) => void;
}

/** The header's attempts control for the open project: "attempt of …" when it is one, and the
 * button that opens the family. */
export default function Attempts({ slug, person, statuses, role, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => {
    setOpen(false);
    button.current?.focus();
  }, []);
  const status = statuses[slug] ?? null;
  const of = status?.attempt_of ?? null;
  return (
    <>
      {of && <AttemptOf of={of} name={statuses[of.slug]?.name} />}
      <button ref={button} type="button" className="secondary attempts-button" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        Attempts
      </button>
      {open &&
        createPortal(
          <FamilyDialog
            slug={slug}
            person={person}
            canStart={(status?.role ?? role) !== "read-only" /* unknown yet: the server refuses */}
            onClose={close}
            onOpen={(next) => {
              setOpen(false);
              onOpen(next);
            }}
          />,
          document.body,
        )}
    </>
  );
}

function FamilyDialog({
  slug,
  person,
  canStart,
  onClose,
  onOpen,
}: {
  slug: string;
  person: string;
  canStart: boolean;
  onClose: () => void;
  onOpen: (slug: string) => void;
}) {
  const attempts = useLoad(`attempts:${slug}`, () => api.attempts(slug));
  const family = attempts.data?.projects ?? null;
  const [failed, setFailed] = useState<string | null>(null); // an attempt that did not start
  const error = failed ?? attempts.error;
  const [starting, setStarting] = useState(false);
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const pressedOutside = useRef(false);

  useEffect(() => {
    heading.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

  async function start(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setFailed(null);
    try {
      const made = await api.startAttempt(slug, person, name.trim(), note.trim());
      onOpen(made.slug);
    } catch (err) {
      setFailed((err as Error).message);
      setBusy(false);
    }
  }

  const shown = new Set((family ?? []).map((p) => p.slug));
  const tops = (family ?? []).filter((p) => p.parent === null || !shown.has(p.parent));
  const branch = (entries: AttemptEntry[]) => (
    <ul className="attempt-list">
      {entries.map((p) => {
        const here = p.slug === slug;
        const label = p.name || p.slug;
        return (
          <li key={p.slug}>
            <button
              type="button"
              className={`attempt${here ? " here" : ""}`}
              aria-current={here ? "true" : undefined}
              aria-label={label}
              onClick={() => (here ? onClose() : onOpen(p.slug))}
            >
              <span className="attempt-name">
                {label}
                {here && <span className="pill">Open now</span>}
              </span>
              <span className="hint">
                {p.parent === null ? "The original" : `Made by ${p.made_by ?? "someone"}, from event ${p.point}`}
                {" · "}
                {new Date(p.made_at).toLocaleString()}
                {p.checkpoint && ` · ${p.checkpoint === "done" ? "Complete" : stageLabel(stageOf(p.checkpoint))}`}
                {p.status && `, ${STATUS_WORDS[p.status].toLowerCase()}`}
              </span>
            </button>
            {(family ?? []).some((c) => c.parent === p.slug) && branch((family ?? []).filter((c) => c.parent === p.slug))}
          </li>
        );
      })}
    </ul>
  );

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        pressedOutside.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (pressedOutside.current && event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        className="modal wide"
        role="dialog"
        aria-modal="true"
        data-keys="own"
        aria-labelledby="attempts-title"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id="attempts-title" ref={heading} tabIndex={-1}>
          Attempts
        </h2>
        <p className="hint">
          An attempt is a copy of the review as it stands, to try other queries, criteria or questions. Nothing done in an
          attempt changes the review it came from.
        </p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {family === null ? !error && <p className="quiet">Loading the attempts…</p> : branch(tops)}
        {canStart &&
          (starting ? (
            <form className="attempt-form" aria-label="Start an attempt" onSubmit={(event) => void start(event)}>
              <label>
                Name
                <input aria-label="Attempt name" value={name} required maxLength={200} onChange={(e) => setName(e.target.value)} />
              </label>
              <label>
                What will you try? (optional)
                <textarea aria-label="Note" value={note} maxLength={4000} onChange={(e) => setNote(e.target.value)} />
              </label>
              <div className="modal-actions">
                <span className="spacer" />
                <button type="button" className="secondary" disabled={busy} onClick={() => setStarting(false)}>
                  Cancel
                </button>
                <button type="submit" disabled={busy || !name.trim()}>
                  {busy ? "Starting…" : "Start"}
                </button>
              </div>
            </form>
          ) : (
            <div className="modal-actions">
              <button type="button" onClick={() => setStarting(true)}>
                Start an attempt
              </button>
              <span className="spacer" />
              <button type="button" className="secondary" onClick={onClose}>
                Close
              </button>
            </div>
          ))}
        {!canStart && (
          <div className="modal-actions">
            <span className="spacer" />
            <button type="button" className="secondary" onClick={onClose}>
              Close
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
