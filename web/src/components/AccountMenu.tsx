// The account's part of the header (#981): who is logged in and the server's own controls. In a wide
// window they stand in the header; under 880px (phone.css) they are behind one Menu button, so the
// header stays one line on a phone. The controls are the same elements either way.
import { useEffect, useRef, useState, type ReactNode } from "react";

interface Props {
  username: string;
  /** The controls, as they stand in the header. */
  children: ReactNode;
}

/** A dialog opened from the menu is over it: it takes its own clicks and Escape, and gives focus back
 * to the control that opened it, so the menu stays open under it. */
const dialogOpen = () => document.querySelector('[role="dialog"][aria-modal="true"]') !== null;

export default function AccountMenu({ username, children }: Props) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPress = (event: MouseEvent) => {
      if (!box.current?.contains(event.target as Node) && !dialogOpen()) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || dialogOpen()) return;
      setOpen(false);
      button.current?.focus();
    };
    // before the dialog's own handler, which closes it: the same Escape must not close both
    document.addEventListener("mousedown", onPress, true);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onPress, true);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  return (
    <div
      ref={box}
      className={open ? "account open" : "account"}
      onBlur={(event) => {
        // Tab past the last control goes on into the page, which the menu must not cover; into a
        // dialog opened from here it stays open. A press outside is onPress's: it may focus nothing
        const to = event.relatedTarget;
        if (to instanceof Node && !box.current?.contains(to) && !dialogOpen()) setOpen(false);
      }}
    >
      <button
        ref={button}
        type="button"
        className="menu-button"
        aria-expanded={open}
        aria-controls="account-items"
        onClick={() => setOpen(!open)}
      >
        Menu
      </button>
      <div id="account-items" className="account-items">
        <span className="avatar" aria-hidden="true">
          {username ? username[0].toUpperCase() : "?"}
        </span>
        <span className="who-is-in">
          Logged in as <strong>{username}</strong>
        </span>
        {children}
      </div>
    </div>
  );
}
