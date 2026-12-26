// What the gathered papers are made of (H13-8): counts by year, venue, author, source and how
// each paper was found, worked out from the paper list the library already shows. Pure functions,
// so the view and its tests share one way of counting.
import type { Paper } from "../../api";
import { connectorLabel } from "../../reviewConfig";

/** One value of a group ("2024", "NeurIPS") with the papers that have it. */
export interface MetadataValue {
  key: string;
  label: string;
  papers: Paper[];
}

/** One way of dividing the library. */
export interface MetadataGroup {
  id: "year" | "venue" | "authors" | "source" | "found";
  label: string;
  values: MetadataValue[];
  /** Whether each paper is counted once (so the counts add up to the library). Authors are not:
   * a paper counts once for each of its authors. */
  once: boolean;
  /** How many values to show before "Show all"; `null` shows every value. */
  first: number | null;
}

/** Values shown for venues and authors before "Show all". */
export const MOST = 10;
const UNKNOWN_YEAR = "Unknown";
const NOT_RECORDED = "Not recorded";

/** The same name whatever its case and spacing: "  NeurIPS " and "neurips" are one venue. */
function fold(name: string): string {
  return name.trim().replace(/\s+/g, " ").toLowerCase();
}

function tidy(name: string): string {
  return name.trim().replace(/\s+/g, " ");
}

/** Group `papers` by the keys `keysOf` gives each (a paper may have several, or none: then
 * `missing`). The label of a key is its first spelling met. */
function collect(papers: Paper[], keysOf: (paper: Paper) => string[], missing: string): MetadataValue[] {
  const found = new Map<string, MetadataValue>();
  const add = (key: string, label: string, paper: Paper) => {
    const value = found.get(key) ?? { key, label, papers: [] };
    if (!value.papers.includes(paper)) value.papers.push(paper); // a name written twice on one paper
    found.set(key, value);
  };
  for (const paper of papers) {
    const names = keysOf(paper).map(tidy).filter((name) => name !== "");
    if (names.length === 0) add("", missing, paper);
    for (const name of names) add(fold(name), name, paper);
  }
  return [...found.values()];
}

/** Most papers first, ties by name; the value for papers with none (key "") last. */
function byCount(values: MetadataValue[]): MetadataValue[] {
  return [...values].sort((a, b) => {
    if ((a.key === "") !== (b.key === "")) return a.key === "" ? 1 : -1;
    return b.papers.length - a.papers.length || a.label.localeCompare(b.label);
  });
}

/** Where a paper came from, in plain words: uploaded, or the database. */
export function sourceLabel(paper: Paper): string {
  const source = (paper.source ?? "").trim();
  return source === "" || source === "upload" ? "Uploaded" : connectorLabel(source);
}

/** How a paper was found, in plain words. `found_via` is `upload`, `search:<run>`,
 * `snowball:<paper>` or `import:<file or source>`; the kind is named, not the run. */
export function foundLabel(paper: Paper): string {
  const via = (paper.found_via ?? "").trim();
  if (via === "" || via === "upload") return "Uploaded";
  if (via === "search" || via.startsWith("search:")) return "Database search";
  if (via === "snowball" || via.startsWith("snowball:")) return "Citation searching";
  if (via === "import" || via.startsWith("import:")) return "Imported search results";
  return "Other";
}

/** The five groups of the metadata view, each with its values and their papers. */
export function metadataGroups(papers: Paper[]): MetadataGroup[] {
  const years = collect(papers, (p) => (typeof p.year === "number" ? [String(p.year)] : []), UNKNOWN_YEAR).sort(
    (a, b) => {
      if ((a.key === "") !== (b.key === "")) return a.key === "" ? 1 : -1; // "Unknown" last
      return Number(a.key) - Number(b.key);
    },
  );
  return [
    { id: "year", label: "Year", values: years, once: true, first: null },
    {
      id: "venue",
      label: "Venue",
      values: byCount(collect(papers, (p) => [p.venue ?? ""], NOT_RECORDED)),
      once: true,
      first: MOST,
    },
    {
      id: "authors",
      label: "Authors",
      values: byCount(collect(papers, (p) => p.authors ?? [], NOT_RECORDED)),
      once: false,
      first: MOST,
    },
    { id: "source", label: "Source", values: byCount(collect(papers, (p) => [sourceLabel(p)], "Uploaded")), once: true, first: null },
    { id: "found", label: "How found", values: byCount(collect(papers, (p) => [foundLabel(p)], "Uploaded")), once: true, first: null },
  ];
}

/** "3 papers", "1 paper". */
export function paperCount(count: number): string {
  return `${count} ${count === 1 ? "paper" : "papers"}`;
}
