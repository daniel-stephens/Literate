// Pieces the Filter and Review pages share: the three-step progress strip, the "before you can
// approve" box, the chips that narrow a list, and the guard that keeps keyboard shortcuts out of
// fields the person is typing in.

export interface Step {
  title: string;
  body: string;
  done: boolean;
}

/** The stage's steps in order, each done or not, with one line of where it is. */
export function Steps({ steps }: { steps: Step[] }) {
  return (
    <ol className="screen-steps">
      {steps.map((step, index) => (
        <li key={step.title} className={step.done ? "done" : undefined}>
          <span className="gather-n" aria-hidden="true">
            {step.done ? "✓" : index + 1}
          </span>
          <span>
            <strong>{step.title}</strong>
            <span className="hint">{step.body}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

/** What still blocks approval (one line each), or that nothing does. */
export function Blockers({ blockers, ready }: { blockers: string[]; ready: string }) {
  return (
    <section className={`readiness${blockers.length === 0 ? " ok" : ""}`} aria-label="Before you approve">
      {blockers.length === 0 ? (
        <p>
          <strong>Ready to approve.</strong> {ready}
        </p>
      ) : (
        <>
          <p>
            <strong>Before you can approve:</strong>
          </p>
          <ul>
            {blockers.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** Toggle chips with a count each; exactly one is chosen. */
export function Chips<T extends string>({
  chips,
  chosen,
  count,
  onChoose,
}: {
  chips: { id: T; label: string }[];
  chosen: T;
  count: (id: T) => number;
  onChoose: (id: T) => void;
}) {
  return (
    <div className="chips" role="group" aria-label="Show">
      {chips.map((c) => (
        <button
          key={c.id}
          type="button"
          className={`chip-button${chosen === c.id ? " chosen" : ""}`}
          aria-pressed={chosen === c.id}
          onClick={() => onChoose(c.id)}
        >
          {c.label} <span className="count">{count(c.id)}</span>
        </button>
      ))}
    </div>
  );
}

/** Whether a key press belongs to a field (or comes with a modifier), not to a page shortcut. */
export function typing(event: KeyboardEvent): boolean {
  if (event.metaKey || event.ctrlKey || event.altKey) return true;
  // a dialog marked data-keys="own" (Feedback) has the keyboard: no page shortcut acts behind it
  // (H12-5c); the Review and Appraisal panels are dialogs whose shortcuts are meant to act
  if (document.querySelector('[data-keys="own"]')) return true;
  const target = event.target;
  if (!(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
}

/** "1 paper" / "3 papers". */
export function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}
