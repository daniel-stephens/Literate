// A dialog over the page (H14-2c1): the backdrop, the box with its heading, and the keyboard and
// pointer rules every dialog shares. Escape or a click on the backdrop closes it; Tab stays inside
// it (the page behind is not reachable while it is open, #593); the cursor starts on the heading
// unless the caller puts it in a field.
import { useEffect, useId, useRef, type FormEvent, type KeyboardEvent, type ReactNode } from "react";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface Props {
  /** The heading, which also names the dialog for a screen reader. */
  title: string;
  /** The wider box, for a list or a table. */
  wide?: boolean;
  /** While true, Escape and a click on the backdrop do not close it: an answer is on its way and
   * must be seen. */
  busy?: boolean;
  onClose: () => void;
  /** Given, the dialog is a form and this is its submit handler. */
  onSubmit?: (event: FormEvent) => void;
  /** The caller puts the cursor in a field of its own; otherwise it starts on the heading. */
  ownFocus?: boolean;
  children: ReactNode;
}

/** A modal dialog. Render it through a portal when it is opened from inside a styled container
 * (the header), so the page's styles apply to its buttons. */
export default function Dialog({ title, wide = false, busy = false, onClose, onSubmit, ownFocus = false, children }: Props) {
  const titleId = useId();
  const box = useRef<HTMLDivElement & HTMLFormElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const pressedOutside = useRef(false); // a selection dragged out of the dialog must not close it

  useEffect(() => {
    if (!ownFocus) heading.current?.focus();
  }, [ownFocus]);

  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

  /** Tab from the last control goes to the first, and Shift+Tab from the first (or the heading)
   * to the last, so focus never reaches the page behind. */
  function keepInside(event: KeyboardEvent) {
    if (event.key !== "Tab" || box.current === null) return;
    const stops = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    if (stops.length === 0) {
      event.preventDefault(); // nothing to move to: stay on the heading
      return;
    }
    const [first, last] = [stops[0], stops[stops.length - 1]];
    const at = document.activeElement;
    const inside = at instanceof HTMLElement && stops.includes(at);
    if (event.shiftKey ? at === first || !inside : at === last) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    }
  }

  const Box = onSubmit ? "form" : "div";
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
      <Box
        ref={box}
        className={wide ? "modal wide" : "modal"}
        role="dialog"
        aria-modal="true"
        data-keys="own"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={keepInside}
        onSubmit={onSubmit}
      >
        <h2 id={titleId} ref={heading} tabIndex={-1}>
          {title}
        </h2>
        {children}
      </Box>
    </div>
  );
}
