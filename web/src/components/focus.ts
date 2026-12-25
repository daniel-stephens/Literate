// Keeping keyboard focus inside whatever is open over the page (H14-2c1, #593, #762): a dialog or a
// side panel that says `aria-modal`. Tab goes round inside it, and closing gives focus back to
// what had it before. `Dialog` uses these; so does a panel with markup of its own.
import { useEffect, useState, type RefObject } from "react";

export const FOCUSABLE =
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
export function tabStops(box: HTMLElement): HTMLElement[] {
  const all = [...box.querySelectorAll<HTMLElement>(FOCUSABLE)];
  return all.filter((el) => {
    const group = groupOf(el, all);
    return group === null || el === (group.find((radio) => radio.checked) ?? group[0]);
  });
}

/** Handle a Tab key so that focus stays inside `box`: from the last stop to the first, Shift+Tab
 * from the first to the last, from something inside that is not a stop to the stop beside it, and
 * from outside back in. With no stops, focus goes to `fallback` (the heading). Other keys are left. */
export function keepTabInside(event: KeyboardEvent, box: HTMLElement, fallback?: HTMLElement | null): void {
  if (event.key !== "Tab") return;
  const stops = tabStops(box);
  const at = document.activeElement;
  const inside = at instanceof HTMLElement && box.contains(at);
  if (stops.length === 0) {
    event.preventDefault(); // nothing to move to
    fallback?.focus();
    return;
  }
  const [first, last] = [stops[0], stops[stops.length - 1]];
  // a focused radio counts as its group's stop, whichever radio of the group it is
  const group = inside ? groupOf(at, [...box.querySelectorAll<HTMLElement>(FOCUSABLE)]) : null;
  const onFirst = at === first || (group?.includes(first as HTMLInputElement) ?? false);
  const onLast = at === last || (group?.includes(last as HTMLInputElement) ?? false);
  const onStop = inside && (stops.includes(at) || group !== null);
  let to: HTMLElement | null = null;
  if (!inside) {
    to = event.shiftKey ? last : first; // from outside, back in
  } else if (!onStop) {
    // on the heading, or on a control that was disabled while it had focus: the stop after it
    // (before it for Shift+Tab), going round at the ends
    const after = (stop: HTMLElement) => (at.compareDocumentPosition(stop) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    to = event.shiftKey ? ([...stops].reverse().find((stop) => !after(stop)) ?? last) : (stops.find(after) ?? first);
  } else if (event.shiftKey ? onFirst : onLast) {
    to = event.shiftKey ? last : first; // round the ends: focus never reaches the page behind
  }
  if (to === null) return;
  event.preventDefault();
  to.focus();
}

/** What is open over the page, innermost last: a viewer opened from a dialog is on top of it, and
 * only the top one keeps Tab, or the two would pull focus back and forth. */
const open: HTMLElement[] = [];

/** Keep Tab inside `box` while the component is mounted. It listens on the window, so Tab is
 * caught also when focus has fallen out (the control that had it was disabled or removed, or
 * plain text was clicked). `fallback` takes focus when the box has no control. */
export function useTabInside(box: RefObject<HTMLElement | null>, fallback?: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const mine = box.current;
    if (mine === null) return;
    open.push(mine);
    const onKey = (event: KeyboardEvent) => {
      if (open[open.length - 1] === mine) keepTabInside(event, mine, fallback?.current);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      open.splice(open.lastIndexOf(mine), 1);
    };
  }, [box, fallback]);
}

/** Give focus back, when the component goes, to what had it when it came (the button that opened
 * it), if that is still on the page. What had focus is noted as the component is first drawn,
 * before anything inside it can take focus (an `autoFocus` field, an effect), so it is the opener. */
export function useFocusBack(): void {
  const [opener] = useState(() => (document.activeElement instanceof HTMLElement ? document.activeElement : null));
  useEffect(
    () => () => {
      if (opener?.isConnected) opener.focus();
    },
    [opener],
  );
}
