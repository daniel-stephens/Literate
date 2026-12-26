// Keeping keyboard focus inside whatever is open over the page (H14-2c1, #593, #762): a dialog or a
// side panel that says `aria-modal`. Tab goes round inside it, and closing gives focus back to
// what had it before. `Dialog` uses these; so does a panel with markup of its own.
import { createElement, useEffect, useRef, useState, type ReactElement, type RefObject } from "react";

/** What Tab stops at. A frame (the PDF in the paper viewer) is a stop: Tab goes into it. The edges
 * (`TabEdge`) are not stops of their own; they only turn focus round. */
export const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), iframe, details > summary, [tabindex]:not([tabindex="-1"]):not([data-tab-edge])';

/** Whether `el` is hidden in a closed `<details>`: everything in it but its own summary. A browser
 * does not focus it, so it is no stop (#762: Tab stuck on a closed note's summary). */
function inClosedDetails(el: HTMLElement): boolean {
  for (let box = el.parentElement?.closest("details"); box; box = box.parentElement?.closest("details")) {
    const own = box.querySelector(":scope > summary");
    if (!box.open && !(own !== null && (own === el || own.contains(el)))) return true;
  }
  return false;
}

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
  const all = [...box.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => !inClosedDetails(el));
  return all.filter((el) => {
    const group = groupOf(el, all);
    return group === null || el === (group.find((radio) => radio.checked) ?? group[0]);
  });
}

/** Handle a Tab key so that focus stays inside `box`: from the last stop to the first, Shift+Tab
 * from the first to the last, from something inside that is not a stop to the stop beside it, and
 * from outside back in. With no stops, focus goes to `fallback` (the heading). Other keys are left. */
export function keepTabInside(event: KeyboardEvent, box: HTMLElement, fallback?: HTMLElement | null): void {
  // a control inside that already moved focus itself (the paper viewer's Page field, #813) has
  // the last word: this listener runs after it, when focus may already be on its new place
  if (event.key !== "Tab" || event.defaultPrevented) return;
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

/** What is open over the page, in the order it opened. */
const open: HTMLElement[] = [];

/** Whether `box` is the one on top: of the open boxes that have no other open box inside them (a
 * panel drawn inside a dialog is on top of it, whichever of the two registered first), the one
 * that opened last (a viewer drawn through a portal is not inside what opened it). A box that is
 * not registered is taken to be on top, so a caller without the hook behaves as before. Only the
 * top box keeps Tab and answers Escape, or one key would act on two layers. */
export function onTop(box: HTMLElement | null): boolean {
  if (box === null || !open.includes(box)) return true;
  const innermost = open.filter((one) => !open.some((other) => other !== one && one.contains(other)));
  return innermost[innermost.length - 1] === box;
}

/** Keep Tab inside `box` while the component is mounted. It listens on the window, so Tab is
 * caught also when focus has fallen out (the control that had it was disabled or removed, or
 * plain text was clicked). `fallback` takes focus when the box has no control. Keys pressed
 * inside a frame do not reach this listener: a box that holds one needs `TabEdge` at its ends. */
export function useTabInside(box: RefObject<HTMLElement | null>, fallback?: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const mine = box.current;
    if (mine === null) return;
    open.push(mine);
    const onKey = (event: KeyboardEvent) => {
      if (onTop(mine)) keepTabInside(event, mine, fallback?.current);
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      open.splice(open.lastIndexOf(mine), 1);
    };
  }, [box, fallback]);
}

/** An edge of a box that holds a frame: put one as the box's first child and one (`end`) as its
 * last. Tab out of the frame is the browser's own move and no key reaches the page, so it lands
 * on the edge, and the edge sends focus round: from the end to the box's first stop, from the
 * start to its last. It is not a stop itself: an empty span that passes focus on at once (not `aria-hidden`, which may not be put on something focusable). */
export function TabEdge({ box, end = false }: { box: RefObject<HTMLElement | null>; end?: boolean }): ReactElement {
  return createElement("span", {
    tabIndex: 0,
    "data-tab-edge": end ? "end" : "start",
    className: "visually-hidden",
    onFocus: () => {
      if (box.current === null) return;
      const stops = tabStops(box.current);
      (end ? stops[0] : stops[stops.length - 1])?.focus();
    },
  });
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

/** Openers of panel chains: the control that opened the first panel of a chain (#762). */
const chainOpeners = new Map<string, HTMLElement | null>();

/** {@link useFocusBack} for a panel that is drawn anew as the person steps to the next item
 * (Next and Previous remount it). Its outer element carries `data-focus-chain={chain}`. A panel
 * drawn while one of the chain is still on the page (a step) keeps the first opener; otherwise
 * the chain starts afresh with whatever has focus. When a panel goes, focus goes back to that opener, if
 * it is still on the page; the next panel of a step then takes focus itself. If the opener has left
 * the page (its row left a filtered table), focus goes to the cell labelled `lastShown` (what the
 * panel showed last), else to the chosen chip of the opener's section, else to that section (#878). */
export function useFocusBackAcross(chain: string, lastShown?: string): void {
  const [opener] = useState(() => {
    // a panel of the chain still on the page (the one being replaced by a step) keeps the first
    // opener, wherever focus is now: on body after a disabled button or a blur (#762 R1-2)
    if (document.querySelector(`[data-focus-chain="${chain}"]`) === null) {
      const had = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      chainOpeners.set(chain, had);
      chainPlaces.set(chain, had?.closest<HTMLElement>("section[aria-label]") ?? null);
    }
    return chainOpeners.get(chain) ?? null;
  });
  const shown = useRef(lastShown);
  useEffect(() => {
    shown.current = lastShown;
  });
  useEffect(
    () => () => {
      if (opener?.isConnected) opener.focus();
      else focusNearOpener(chainPlaces.get(chain) ?? null, shown.current);
    },
    [opener, chain],
  );
}

/** What a grid cell's label adds when the cell needs the person's check (Review, Appraisal). */
export const NEEDS_CHECK = ", needs your check";

/** The sections the chains' openers were in, for when an opener has left the page (#878). */
const chainPlaces = new Map<string, HTMLElement | null>();

/** The opener left the page (its row left a filtered table, #878): focus the cell of what the panel
 * showed last (a button labelled `lastShown`, or that plus {@link NEEDS_CHECK}) if it is drawn, else the chosen
 * chip of the opener's section, else that section itself, so focus is never left on `body`. */
function focusNearOpener(place: HTMLElement | null, lastShown: string | undefined): void {
  if (place === null || !place.isConnected) return;
  // exactly the label, or the label of a cell that needs a check: not a paper whose title starts alike
  const labels = lastShown === undefined ? [] : [lastShown, `${lastShown}${NEEDS_CHECK}`];
  const buttons = [...place.querySelectorAll<HTMLElement>("button[aria-label]")];
  const cell = buttons.find((b) => labels.includes(b.getAttribute("aria-label") ?? ""));
  // the chosen chip of the section's filter (Chips' group), not a pressed view toggle beside it
  const chip = place.querySelector<HTMLElement>('.chips [aria-pressed="true"]:not(:disabled)');
  const target = cell ?? chip;
  if (target) {
    target.focus();
    return;
  }
  if (!place.hasAttribute("tabindex")) place.tabIndex = -1; // a section takes focus only so
  place.focus();
}
