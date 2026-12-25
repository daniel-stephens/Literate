// A dialog over the page (H14-2c1): the backdrop, the box with its heading, and the keyboard and
// pointer rules every dialog shares. Escape or a click on the backdrop closes it; Tab stays inside
// it (the page behind is not reachable while it is open, #593); the cursor starts on the heading
// unless the caller puts it in a field, and goes back to where it was when the dialog closes.
import { useEffect, useId, useRef, type FormEvent, type ReactNode } from "react";
import "./Dialog.css";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** The radio buttons of `radio`'s group among `all`, or null when it is not a grouped radio. */
function groupOf(radio: Element | null, all: HTMLElement[]): HTMLInputElement[] | null {
  if (!(radio instanceof HTMLInputElement) || radio.type !== "radio" || radio.name === "") return null;
  return all.filter(
    (other): other is HTMLInputElement =>
      other instanceof HTMLInputElement && other.type === "radio" && other.name === radio.name && other.form === radio.form,
  );
}

/** The places Tab stops at inside `box`, in order. A radio group is one stop, as in a browser:
 * its checked radio, or its first when none is checked. */
function tabStops(box: HTMLElement): HTMLElement[] {
  const all = [...box.querySelectorAll<HTMLElement>(FOCUSABLE)];
  return all.filter((el) => {
    const group = groupOf(el, all);
    return group === null || el === (group.find((radio) => radio.checked) ?? group[0]);
  });
}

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
  /** The caller puts the cursor in a field of its own; otherwise, or if that field cannot take
   * it, it starts on the heading. */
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

  // Closing gives focus back to what had it when the dialog opened (the button that opened it),
  // if that is still on the page. First among the effects, so it sees the opener, not the heading.
  useEffect(() => {
    const had = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    // a field inside the dialog that took focus first (autoFocus) is not what opened it
    const opener = had !== null && !box.current?.contains(had) ? had : null;
    return () => {
      if (opener?.isConnected) opener.focus();
    };
  }, []);

  useEffect(() => {
    if (!ownFocus) {
      heading.current?.focus();
      return;
    }
    // the caller's field may be disabled and refuse the cursor: then the heading takes it, so
    // focus is never left on the page behind. After this render's effects, the caller's included.
    const check = setTimeout(() => {
      if (!box.current?.contains(document.activeElement)) heading.current?.focus();
    }, 0);
    return () => clearTimeout(check);
  }, [ownFocus]);

  // On the window, not the box: Tab must be caught also when focus has fallen out of the dialog
  // (the button just pressed was disabled or removed, or plain text was clicked).
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (!busy) onClose();
        return;
      }
      if (event.key !== "Tab" || box.current === null) return;
      const stops = tabStops(box.current);
      const at = document.activeElement;
      const inside = at instanceof HTMLElement && box.current.contains(at);
      if (stops.length === 0) {
        event.preventDefault(); // nothing to move to: the heading
        heading.current?.focus();
        return;
      }
      const [first, last] = [stops[0], stops[stops.length - 1]];
      // a focused radio counts as its group's stop, whichever radio of the group it is
      const group = inside ? groupOf(at, [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)]) : null;
      const onFirst = at === first || (group?.includes(first as HTMLInputElement) ?? false);
      const onLast = at === last || (group?.includes(last as HTMLInputElement) ?? false);
      const onStop = inside && (stops.includes(at) || group !== null);
      let to: HTMLElement | null = null;
      if (!inside) {
        to = event.shiftKey ? last : first; // from outside the dialog, back into it
      } else if (!onStop) {
        // on the heading, or on a control that was disabled while it had focus: the stop after
        // it (before it for Shift+Tab), going round at the ends
        const after = (stop: HTMLElement) => (at.compareDocumentPosition(stop) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
        to = event.shiftKey ? ([...stops].reverse().find((stop) => !after(stop)) ?? last) : (stops.find(after) ?? first);
      } else if (event.shiftKey ? onFirst : onLast) {
        to = event.shiftKey ? last : first; // round the ends: focus never reaches the page behind
      }
      if (to === null) return;
      event.preventDefault();
      to.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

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
