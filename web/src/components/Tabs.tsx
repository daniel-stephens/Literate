// Tabs over parts of one page (H14-1d): a row of tabs and the panel each one shows. The panels
// stay mounted while hidden, so a form left half-filled in one tab is still there on return.
import { useRef, type KeyboardEvent, type ReactNode } from "react";
import "./Tabs.css";

/** One tab: its id (used in the element ids), its label, and a count to show beside it. */
export interface Tab {
  id: string;
  label: string;
  count?: number;
}

/** The element id of the tab `id` in the row that `prefix` names. */
export const tabId = (prefix: string, id: string) => `${prefix}-tab-${id}`;
/** The element id of that tab's panel. */
export const panelId = (prefix: string, id: string) => `${prefix}-panel-${id}`;

interface Props {
  /** What the tabs are of, for a screen reader ("Scoping"). */
  label: string;
  /** Starts the element ids, so a tab and its panel can name each other. */
  prefix: string;
  tabs: Tab[];
  selected: string;
  onSelect: (id: string) => void;
}

/** The row of tabs. Left and Right move to the neighbouring tab and select it, Home and End go to
 * the first and last; Tab leaves the row for the selected panel. */
export default function Tabs({ label, prefix, tabs, selected, onSelect }: Props) {
  const row = useRef<HTMLDivElement>(null);

  function onKey(event: KeyboardEvent) {
    if (event.altKey || event.ctrlKey || event.metaKey) return; // the browser's own: Back, Forward
    const at = tabs.findIndex((tab) => tab.id === selected);
    const to =
      event.key === "ArrowRight"
        ? (at + 1) % tabs.length
        : event.key === "ArrowLeft"
          ? (at - 1 + tabs.length) % tabs.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? tabs.length - 1
              : -1;
    if (to < 0) return;
    event.preventDefault();
    onSelect(tabs[to].id);
    row.current?.querySelector<HTMLElement>(`#${CSS.escape(tabId(prefix, tabs[to].id))}`)?.focus();
  }

  return (
    <div ref={row} className="tabs" role="tablist" aria-label={label} onKeyDown={onKey}>
      {tabs.map((tab) => (
        <button
          key={tab.id}
          type="button"
          role="tab"
          id={tabId(prefix, tab.id)}
          aria-selected={tab.id === selected}
          aria-controls={panelId(prefix, tab.id)}
          tabIndex={tab.id === selected ? 0 : -1}
          onClick={() => onSelect(tab.id)}
        >
          {tab.label}
          {/* read with the label: "Sources 3" */}
          {tab.count !== undefined && (
            <>
              {" "}
              <span className="tab-count">{tab.count}</span>
            </>
          )}
        </button>
      ))}
    </div>
  );
}

/** The panel of the tab `id`: drawn always, hidden unless its tab is selected. */
export function TabPanel({ prefix, id, selected, children }: { prefix: string; id: string; selected: string; children: ReactNode }) {
  return (
    <div role="tabpanel" id={panelId(prefix, id)} aria-labelledby={tabId(prefix, id)} hidden={id !== selected}>
      {children}
    </div>
  );
}
