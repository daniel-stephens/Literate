// A dialog over the page (H14-2c1): the backdrop, the box with its heading, and the keyboard and
// pointer rules every dialog shares. Escape or a click on the backdrop closes it; Tab stays inside
// it (the page behind is not reachable while it is open, #593); the cursor starts on the heading
// unless the caller puts it in a field, and goes back to where it was when the dialog closes.
import { useEffect, useId, useRef, type FormEvent, type ReactNode } from "react";
import "./Dialog.css";
import { onTop, useFocusBack, useTabInside } from "./focus";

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

  // closing gives focus back to the button that opened it
  useFocusBack();
  useTabInside(box, heading);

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

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy && onTop(box.current)) onClose(); // a panel open over it closes first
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
