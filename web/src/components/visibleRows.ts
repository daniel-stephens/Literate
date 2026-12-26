// Only the rows near the window drawn in a long list (H14-3b). A library of thousands of papers,
// or a screening queue as long, would otherwise put every row in the page at once. A short list is
// drawn whole, as before: windowing starts only past `from` rows.
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

/** The rows of a list to draw, and the room to leave for the rows not drawn. */
export interface RowRange {
  /** The first row drawn. */
  start: number;
  /** One past the last row drawn. */
  end: number;
  /** Pixels for the rows before `start`. */
  before: number;
  /** Pixels for the rows after `end`. */
  after: number;
}

/** Which of `count` rows of about `rowHeight` pixels fall in the scroller's view, with `overscan`
 * rows either side. `listTop` is where the list's first row is, in pixels from the top of the
 * scroller's view (negative once scrolled past); `viewport` is the view's height. */
export function visibleRange(count: number, rowHeight: number, listTop: number, viewport: number, overscan: number): RowRange {
  const height = Math.max(rowHeight, 1);
  const first = Math.floor(-listTop / height);
  const last = Math.ceil((viewport - listTop) / height);
  const start = Math.min(Math.max(first - overscan, 0), count);
  const end = Math.max(Math.min(last + overscan, count), start);
  return { start, end, before: start * height, after: (count - end) * height };
}

/** What scrolls the list up and down: the list itself (the screening queue scrolls on its own),
 * else its nearest ancestor that does, else null for the window. */
function scrollerOf(element: HTMLElement): HTMLElement | null {
  for (let at: HTMLElement | null = element; at !== null; at = at.parentElement) {
    const overflow = getComputedStyle(at).overflowY;
    if ((overflow === "auto" || overflow === "scroll") && at.scrollHeight > at.clientHeight) return at;
  }
  return null;
}

/** What to draw, in order: a row by its index, or room (pixels) for rows not drawn. */
export type Piece = { row: number } | { room: number; key: string };

/** The pieces for `range` over `count` rows of `height` pixels, with the row `keep` drawn in its
 * place when it lies outside the window (the room around it split in two). */
export function piecesOf(range: RowRange, count: number, height: number, keep = -1): Piece[] {
  const pieces: Piece[] = [];
  const room = (from: number, to: number, key: string) => {
    if (to > from) pieces.push({ room: (to - from) * height, key });
  };
  if (keep >= 0 && keep < range.start) {
    room(0, keep, "before-kept");
    pieces.push({ row: keep });
    room(keep + 1, range.start, "before");
  } else {
    room(0, range.start, "before");
  }
  for (let i = range.start; i < range.end; i += 1) pieces.push({ row: i });
  if (keep >= range.end && keep < count) {
    room(range.end, keep, "after");
    pieces.push({ row: keep });
    room(keep + 1, count, "after-kept");
  } else {
    room(range.end, count, "after");
  }
  return pieces;
}

/** The height of a row, with the gap after it, from the rows drawn in `list`: from the first row
 * to the last of the window's own run of rows. A kept row drawn away from the window is a run of
 * its own, with room between, and is not counted with it. Null when it cannot be told yet. */
function rowHeightOf(list: HTMLElement): number | null {
  const runs: Element[][] = [[]];
  for (const child of Array.from(list.children)) {
    if ((child as HTMLElement).dataset.spacer) runs.push([]);
    else runs[runs.length - 1].push(child);
  }
  const rows = runs.reduce((longest, run) => (run.length > longest.length ? run : longest), [] as Element[]);
  if (rows.length < 2) return null;
  const span = rows[rows.length - 1].getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top;
  return span > 0 ? span / rows.length : null;
}

export interface VisibleRows {
  /** Put on the element that holds the rows (a `tbody`, a `ul`). */
  ref: RefObject<HTMLElement | null>;
  /** What to draw, in order; every row when the list is short. Room is drawn as an empty row
   * (`<tr data-spacer>` with one cell, or `<li data-spacer>`) of that height. */
  pieces: Piece[];
}

/** Draw only the rows of a list of `count` near the scroller's view. Rows are about `rowHeight`
 * pixels high to begin with; the height is then measured from the rows drawn. `keep` is a row
 * that stays drawn wherever it is (the one open beside the list), so scrolling never takes it, or
 * focus on it, away. */
export function useVisibleRows(count: number, { rowHeight = 44, from = 120, overscan = 12, keep = -1 } = {}): VisibleRows {
  const ref = useRef<HTMLElement | null>(null);
  const windowed = count > from;
  const [height, setHeight] = useState(rowHeight);
  // the range is for a list of `count` rows: a list that grew or shrank (loaded, filtered) starts
  // again from its top until the next measure, so it is never drawn empty while rows exist
  const [state, setState] = useState(() => ({ count, range: visibleRange(count, rowHeight, 0, window.innerHeight, overscan) }));
  let range = state.range;
  if (state.count !== count) {
    range = visibleRange(count, height, 0, window.innerHeight, overscan);
    setState({ count, range });
  }
  const setRange = useCallback((next: RowRange) => setState((now) => (now.range.start === next.start && now.range.end === next.end ? now : { count: now.count, range: next })), []);

  const measure = useCallback(() => {
    const list = ref.current;
    if (list === null || !windowed) return;
    const scroller = scrollerOf(list);
    // where the first row is, from the top of the scroller's view
    const top = scroller === list ? -list.scrollTop : list.getBoundingClientRect().top - (scroller ? scroller.getBoundingClientRect().top : 0);
    const viewport = scroller ? scroller.clientHeight : window.innerHeight;
    const next = visibleRange(count, height, top, viewport, overscan);
    setRange(next);
  }, [count, height, overscan, windowed, setRange]);

  // the rows drawn tell the real height, once: measured again and again, rows of a different
  // height coming into view would change the room left for the others, which moves the scroll,
  // which draws other rows, without end
  const measured = useRef(false);
  useLayoutEffect(() => {
    const list = ref.current;
    if (list === null || !windowed || measured.current) return;
    const measuredHeight = rowHeightOf(list);
    if (measuredHeight === null) return;
    measured.current = true;
    setHeight(measuredHeight);
  }, [range, windowed]);

  useEffect(() => {
    if (ref.current === null || !windowed) return;
    let frame = 0;
    const later = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    measure();
    // any scroll, caught on its way down: the scroller is found again at each measure, so a list
    // that starts to scroll itself once it has rows (the screening queue) is followed too
    document.addEventListener("scroll", later, { capture: true, passive: true });
    window.addEventListener("resize", later);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("scroll", later, { capture: true });
      window.removeEventListener("resize", later);
    };
  }, [measure, windowed]);

  if (!windowed) return { ref, pieces: Array.from({ length: count }, (_, row) => ({ row })) };
  const start = Math.min(range.start, count);
  const shown = { start, end: Math.max(Math.min(range.end, count), start), before: 0, after: 0 };
  return { ref, pieces: piecesOf(shown, count, height, keep) };
}
