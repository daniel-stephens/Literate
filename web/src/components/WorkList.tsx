// The list beside the work in hand (#1013): the papers of the Review page, the studies of the
// Appraisal page. Each says in words what it waits for; the mark before it is drawn by index.css
// (`.paper-state`). Where the page has no room for the list, index.css shows WorkPicker instead.
import { useEffect, type RefObject } from "react";
import { count } from "../Workbench";
import { useVisibleRows } from "./visibleRows";

export interface WorkItem {
  id: string;
  title: string;
  /** A short fact before the state: a paper's year. */
  note: string | null;
  /** Whether it needs the person. */
  needs: boolean;
  mark: "problem" | "needs" | "done" | "none";
  /** What it waits for, or who checked it. */
  words: string;
  /** Marks before the title in the drop-down, which has no room for words. */
  flags: string;
}

/** The drop-down for a page with no room for the list: one item back, any item, one item on. */
export function WorkPicker({ one, items, chosen, held, onChoose, many = `${one}s` }: { one: string; many?: string; items: WorkItem[]; chosen: string; held: boolean; onChoose: (id: string) => void }) {
  const index = items.findIndex((item) => item.id === chosen);
  const name = (word: string) => word[0].toUpperCase() + word.slice(1);
  return (
    <nav className="workspace-nav" aria-label={name(many)}>
      <button type="button" className="secondary small" disabled={held || index <= 0} onClick={() => onChoose(items[index - 1].id)}>
        ← Previous
      </button>
      <label>
        <span className="hint">
          {name(one)} {index + 1} of {items.length}
        </span>
        <select aria-label={name(one)} value={chosen} disabled={held} onChange={(e) => onChoose(e.target.value)}>
          {items.map((item) => (
            <option key={item.id} value={item.id}>
              {item.flags}
              {item.title}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="secondary small" disabled={held || index === items.length - 1} onClick={() => onChoose(items[index + 1].id)}>
        Next →
      </button>
    </nav>
  );
}

/** The list, each item with what it waits for or who checked it. */
export default function WorkList({
  label,
  one,
  many = `${one}s`,
  items,
  chosen,
  held,
  onChoose,
}: {
  label: string;
  /** What one item is called: "paper". */
  one: string;
  many?: string;
  items: WorkItem[];
  chosen: string;
  /** Unsaved work holds the item in hand: no other can be chosen. */
  held: boolean;
  onChoose: (id: string) => void;
}) {
  const { ref, pieces } = useVisibleRows(items.length, { rowHeight: 62, keep: items.findIndex((r) => r.id === chosen) });
  // the one in hand is in the list's view: when "Go to the next" chose one further down, and when
  // the list comes on screen (the chat was closed) after the drop-down chose one
  useEffect(() => {
    const list = ref.current;
    if (!list) return;
    const show = () => {
      const here = list.querySelector('[aria-current="true"]')?.getBoundingClientRect();
      const view = list.getBoundingClientRect();
      if (!here || view.height === 0) return;
      if (here.top < view.top) list.scrollTop -= view.top - here.top;
      else if (here.bottom > view.bottom) list.scrollTop += here.bottom - view.bottom;
    };
    show();
    if (typeof ResizeObserver === "undefined") return;
    let hidden = list.getBoundingClientRect().height === 0;
    const observer = new ResizeObserver(() => {
      const gone = list.getBoundingClientRect().height === 0;
      if (hidden && !gone) show(); // not at every size: the person may have scrolled the list
      hidden = gone;
    });
    observer.observe(list);
    return () => observer.disconnect();
  }, [chosen, ref]);
  return (
    <section className="paper-list" aria-label={label}>
      <p className="hint">
        {items.some((r) => r.needs) && "Needs you first · "}
        {count(items.length, one, many)}
      </p>
      <ul className="queue-list" ref={ref as RefObject<HTMLUListElement>}>
        {pieces.map((piece) => {
          if (!("row" in piece)) return <li key={piece.key} data-spacer="true" aria-hidden="true" style={{ height: piece.room, flex: "none" }} />;
          const item = items[piece.row];
          const here = item.id === chosen;
          return (
            <li key={item.id} aria-setsize={items.length} aria-posinset={piece.row + 1}>
              <button
                type="button"
                className={`queue-row paper-state ${item.mark}${here ? " chosen" : ""}`}
                aria-current={here ? "true" : undefined}
                disabled={held && !here}
                onClick={() => onChoose(item.id)}
              >
                <span className="queue-title">{item.title}</span>
                <span className="queue-meta">
                  {item.note && <span>{item.note} ·</span>}
                  <span>{item.words}</span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
