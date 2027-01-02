// Reading the export files for the Downloads panel's viewer (H5-18). The exports are written by
// `src/literate/export/` and `src/literate/core/synthesis.py`, so only what they use is read:
// Markdown headings, paragraphs, `-` and numbered lists, pipe tables, fenced code blocks, inline code,
// `**bold**`, `*italic*`, `[text](target "title")` links, backslash escapes and the entities `&amp;`
// `&lt;` `&gt;` `&quot;`; CSV as RFC 4180 writes it; the Mermaid flowchart of `prisma.md` as
// `src/literate/core/prisma.py` writes it; and BibTeX as `src/literate/export/citations.py` writes it
// (H9-1b). Nothing becomes HTML: the viewer renders these pieces as React elements, so a `<script>`
// in a file stays text.

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "strong"; children: Inline[] }
  | { kind: "em"; children: Inline[] }
  /** A link's target: a path inside the project folder shows only its text and title; a web
   * address (`href`, kept for the chat's replies) is a link (#1086). */
  | { kind: "link"; children: Inline[]; title: string | null; href?: string };

/** A list one level down, under one item of its parent (#1086). */
export type SubList = { ordered: boolean; items: Inline[][]; start?: number };

export type Block =
  | { kind: "heading"; level: number; inlines: Inline[] }
  | { kind: "para"; inlines: Inline[] }
  /** `start`: a numbered list's first number, when it is not 1; `sub[i]`: the list indented
   * under item `i`, when any item has one (#1086). */
  | { kind: "list"; ordered: boolean; items: Inline[][]; start?: number; sub?: (SubList | undefined)[] }
  | { kind: "table"; head: Inline[][]; rows: Inline[][][] }
  | { kind: "code"; lang: string; text: string };

/** How the viewer shows a file, from its name; `null` for a file it cannot show (the zip). */
export type FileKind = "markdown" | "csv" | "json" | "bibtex" | "text";

export function fileKind(name: string): FileKind | null {
  const dot = name.lastIndexOf(".");
  const ext = dot < 0 ? "" : name.slice(dot + 1).toLowerCase();
  if (ext === "md") return "markdown";
  if (ext === "csv") return "csv";
  if (ext === "json") return "json";
  if (ext === "bib") return "bibtex";
  if (ext === "txt" || ext === "yaml") return "text";
  return null;
}

const ENTITIES: Record<string, string> = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"' };

/** The inline pieces of one line of Markdown. */
export function inlines(line: string): Inline[] {
  const out: Inline[] = [];
  let text = "";
  const flush = () => {
    if (text) out.push({ kind: "text", text });
    text = "";
  };
  let i = 0;
  while (i < line.length) {
    const rest = line.slice(i);
    const ch = line[i];
    if (ch === "\\" && i + 1 < line.length && /[!-/:-@[-`{-~]/.test(line[i + 1])) {
      text += line[i + 1];
      i += 2;
      continue;
    }
    if (ch === "&") {
      const entity = /^&(amp|lt|gt|quot);/.exec(rest);
      if (entity) {
        text += ENTITIES[entity[0]];
        i += entity[0].length;
        continue;
      }
    }
    if (ch === "`") {
      // A code span opens with a run of backticks and closes at the next run of the same length,
      // so `` a`b `` holds a backtick; one space on each side is padding (CommonMark).
      const open = /^`+/.exec(rest)![0];
      const close = new RegExp(`(?<!\`)${open}(?!\`)`, "g");
      close.lastIndex = i + open.length;
      const end = close.exec(line);
      if (end) {
        let code = line.slice(i + open.length, end.index);
        if (code.length > 1 && code.startsWith(" ") && code.endsWith(" ") && code.trim()) code = code.slice(1, -1);
        flush();
        out.push({ kind: "code", text: code });
        i = end.index + open.length;
        continue;
      }
      text += open; // no closing run: the backticks are text
      i += open.length;
      continue;
    }
    if (ch === "[") {
      // a target may hold one level of balanced parentheses, as DOIs do (#1086 R2-2)
      const link = /^\[((?:\\.|[^\]\\])*)\]\(((?:[^()\s]|\([^()\s]*\))*)(?:\s+"([^"]*)")?\)/.exec(rest);
      if (link) {
        flush();
        const web = /^https?:\/\//i.test(link[2]); // a web address, kept for the chat (#1086)
        out.push({ kind: "link", children: inlines(link[1]), title: link[3] ?? null, ...(web ? { href: link[2] } : {}) });
        i += link[0].length;
        continue;
      }
    }
    if (rest.startsWith("**")) {
      const end = line.indexOf("**", i + 2);
      if (end > i + 2) {
        flush();
        out.push({ kind: "strong", children: inlines(line.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if (ch === "*" && line[i + 1] !== " ") {
      const end = line.indexOf("*", i + 1);
      if (end > i + 1 && line[end - 1] !== " ") {
        flush();
        out.push({ kind: "em", children: inlines(line.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    text += ch;
    i += 1;
  }
  flush();
  return out;
}

/** The cells of one pipe-table row; a `\|` stays in its cell, and a `|` inside inline code too.
 * Inside inline code a `\|` is a plain `|`, as GFM reads it (the checklist exporters escape every `|`). */
function cells(line: string): string[] {
  let body = line.trim();
  if (body.startsWith("|")) body = body.slice(1);
  if (body.endsWith("|") && !body.endsWith("\\|")) body = body.slice(0, -1);
  const out: string[] = [];
  let cell = "";
  let code = 0; // the length of the backtick run that opened the code span, 0 outside code
  for (let i = 0; i < body.length; i++) {
    const ch = body[i];
    if (ch === "\\" && body[i + 1] === "|") {
      cell += code ? "|" : "\\|";
      i += 1;
    } else if (ch === "\\" && body[i + 1] === "`" && !code) {
      cell += "\\`"; // an escaped backtick opens no code, as in inlines()
      i += 1;
    } else if (ch === "`") {
      let run = 1;
      while (body[i + run] === "`") run += 1;
      // as in inlines(), a run opens code only when a run of the same length closes it later
      if (!code && closingRun(body, i + run, run)) code = run;
      else if (run === code) code = 0;
      cell += body.slice(i, i + run);
      i += run - 1;
    } else if (ch === "|" && !code) {
      out.push(cell.trim());
      cell = "";
    } else {
      cell += ch;
    }
  }
  out.push(cell.trim());
  return out;
}

/** Whether a run of exactly `length` backticks starts at or after `from`. */
function closingRun(text: string, from: number, length: number): boolean {
  for (let i = from; i < text.length; i++) {
    if (text[i] !== "`") continue;
    let run = 1;
    while (text[i + run] === "`") run += 1;
    if (run === length) return true;
    i += run - 1;
  }
  return false;
}

const SEPARATOR = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;

/** The blocks of a Markdown file. With `breaks` (the chat's replies, #1086) a paragraph keeps its
 * single line breaks instead of joining its lines with a space. */
export function markdown(source: string, { breaks = false }: { breaks?: boolean } = {}): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let para: string[] = [];
  type Open = { ordered: boolean; items: string[]; start: number };
  let list: (Open & { sub: (Open | undefined)[] }) | null = null;
  const starting = (o: Open) => (o.ordered && o.start !== 1 ? { start: o.start } : {});
  const end = () => {
    if (para.length) out.push({ kind: "para", inlines: inlines(para.join(breaks ? "\n" : " ")) });
    if (list) {
      const sub = list.sub.some(Boolean)
        ? { sub: list.items.map((_, i) => list?.sub[i]).map((o) => (o ? { ordered: o.ordered, items: o.items.map(inlines), ...starting(o) } : undefined)) }
        : {};
      out.push({ kind: "list", ordered: list.ordered, items: list.items.map(inlines), ...starting(list), ...sub });
    }
    para = [];
    list = null;
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    // A fence may be longer than three backticks (the strategy export lengthens it past any run
    // in a query); it closes only on a run at least as long.
    const fence = /^(`{3,})\s*([^`\s]*)\s*$/.exec(line);
    if (fence) {
      end();
      const body: string[] = [];
      const closes = (l: string) => {
        const run = /^(`{3,})\s*$/.exec(l);
        return run !== null && run[1].length >= fence[1].length;
      };
      i += 1;
      while (i < lines.length && !closes(lines[i])) body.push(lines[i++]);
      out.push({ kind: "code", lang: fence[2], text: body.join("\n") });
      continue;
    }
    if (line.trimStart().startsWith("|") && i + 1 < lines.length && SEPARATOR.test(lines[i + 1])) {
      end();
      const head = cells(line).map(inlines);
      const rows: Inline[][][] = [];
      i += 2;
      while (i < lines.length && lines[i].trimStart().startsWith("|")) rows.push(cells(lines[i++]).map(inlines));
      i -= 1;
      out.push({ kind: "table", head, rows });
      continue;
    }
    const heading = /^(#{1,6}) (.*)$/.exec(line);
    if (heading) {
      end();
      out.push({ kind: "heading", level: heading[1].length, inlines: inlines(heading[2]) });
      continue;
    }
    // an indented marker inside a list is a list under the item before it, one level deep (#1086)
    const marker: RegExp = list ? /^\s*(?:([-*])|(\d+)\.) (.*)$/ : /^(?:([-*])|(\d+)\.) (.*)$/;
    const item: RegExpExecArray | null = marker.exec(line);
    if (item) {
      const ordered: boolean = item[2] !== undefined;
      const start = ordered ? Number(item[2]) : 1;
      if (list && /^\s/.test(line)) {
        const at = list.items.length - 1;
        const under = list.sub[at];
        if (under && under.ordered === ordered) under.items.push(item[3]);
        else list.sub[at] = { ordered, items: [item[3]], start };
        continue;
      }
      if (para.length || (list && list.ordered !== ordered)) end();
      list = list ?? { ordered, items: [], start, sub: [] };
      list.items.push(item[3]);
      continue;
    }
    if (line.trim() === "") {
      // a blank line between items keeps the list open, so "1. … 2. … 3." keeps its numbers (#1086)
      if (!list) end();
      continue;
    }
    if (list && /^\s+\S/.test(line)) {
      list.items[list.items.length - 1] += ` ${line.trim()}`; // a wrapped list item
      continue;
    }
    if (list) end();
    para.push(line.trim());
  }
  end();
  return out;
}

/** The rows of a CSV file as RFC 4180 writes it: quoted fields may hold commas, quotes (doubled)
 * and line breaks. A trailing line break ends the last row; it does not start an empty one. */
export function csv(source: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  let sawField = false; // a quoted empty field is still a field
  let i = source.charCodeAt(0) === 0xfeff ? 1 : 0; // a byte-order mark is not part of the first name
  for (; i < source.length; i++) {
    const ch = source[i];
    if (quoted) {
      if (ch === '"' && source[i + 1] === '"') {
        field += '"';
        i += 1;
      } else if (ch === '"') {
        quoted = false;
      } else {
        field += ch;
      }
    } else if (ch === '"' && field === "") {
      quoted = true;
      sawField = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && source[i + 1] === "\n") i += 1;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
      sawField = false;
    } else {
      field += ch;
    }
  }
  if (field !== "" || row.length || sawField) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

/** A JSON file indented for reading; the text as it is when it is not valid JSON. */
export function prettyJson(source: string): string {
  try {
    return JSON.stringify(JSON.parse(source), null, 2);
  } catch {
    return source;
  }
}

/** One box of a flowchart: its label, one string per line, the row it sits in (0 at the top), the
 * subgraph it was given its label in (`null` outside any), and the box it is drawn beside, if any. */
export interface FlowNode {
  id: string;
  lines: string[];
  layer: number;
  group: string | null;
  /** The box this one hangs off to the side of, in the same row: where records leave the flow. */
  beside: string | null;
}

export interface Flow {
  nodes: FlowNode[];
  edges: { from: string; to: string }[];
  /** The subgraphs, in the order written; they are drawn as columns. */
  groups: { id: string; title: string }[];
}

const FLOW_ID = "[A-Za-z_][\\w-]*";
/** One box of a line, `id` or `id["label"]`, and the arrow or the end of the line after it. A label
 * holds no `"` (`prisma.py` writes it as `#quot;`), so an arrow inside a label stays in the label. */
const FLOW_PIECE = new RegExp(`\\s*(${FLOW_ID})(?:\\["([^"]*)"\\])?\\s*(-->|$)`, "y");
const FLOW_GROUP = new RegExp(`^subgraph\\s+(${FLOW_ID})\\s*\\[(.*)\\]$`);
const FLOW_ESCAPES: Record<string, string> = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "#quot;": '"' };

/** The lines of a box's label: `<br/>` breaks a line, and the escapes `prisma.py` writes for a
 * person's text (`&amp;`, `&lt;`, `#quot;`) are the characters again. (`prisma.py` does not escape
 * `#`, so a person's own `#quot;` also shows as a quote mark.) */
function flowLines(label: string): string[] {
  return label.split(/<br\s*\/?>/).map((line) => line.replace(/&amp;|&lt;|&gt;|#quot;/g, (e) => FLOW_ESCAPES[e]).trim());
}

/**
 * A Mermaid flowchart as boxes in rows, with its arrows; `null` for anything this does not read.
 *
 * Only what `prisma.py` writes is read: `flowchart TD`, boxes as `id["label"]`, arrows as
 * `a --> b`, and `subgraph id [title]` … `end`. One line of anything else makes the whole chart
 * `null`, so the viewer shows the text and never a diagram with a piece missing. A box is in the row
 * below the lowest box that points at it; a box nothing points at sits just above the first box it
 * feeds. A box where the flow ends, with one box pointing at it, sits beside that box and not below
 * it when the flow goes on from there to another box, as the exclusions of a PRISMA diagram do, so
 * no arrow to a later row has to pass behind it.
 */
export function flowchart(source: string): Flow | null {
  const lines = source
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("%%"));
  if (!lines.length || !/^flowchart\s+(TD|TB)$/.test(lines[0])) return null;
  const nodes = new Map<string, { label: string | null; group: string | null }>();
  const edges: { from: string; to: string }[] = [];
  const groups: { id: string; title: string }[] = [];
  let group: string | null = null;
  for (const line of lines.slice(1)) {
    const opened = FLOW_GROUP.exec(line);
    if (opened) {
      if (group !== null) return null; // a subgraph inside a subgraph
      group = opened[1];
      groups.push({ id: group, title: opened[2].trim() });
      continue;
    }
    if (line === "end") {
      if (group === null) return null;
      group = null;
      continue;
    }
    const ids: string[] = [];
    for (let at = 0, more = true; more; at = FLOW_PIECE.lastIndex) {
      FLOW_PIECE.lastIndex = at;
      const match = FLOW_PIECE.exec(line);
      if (!match) return null;
      const [, id, label, arrow] = match;
      more = arrow !== "";
      const known = nodes.get(id);
      // where a box gets its label is where it belongs: `inc` is named inside both columns of the
      // PRISMA 2020 flow and labelled below them
      if (!known) nodes.set(id, { label: label ?? null, group });
      else if (label !== undefined && known.label === null) nodes.set(id, { label, group });
      ids.push(id);
    }
    for (let i = 1; i < ids.length; i++) edges.push({ from: ids[i - 1], to: ids[i] });
  }
  if (group !== null || nodes.size === 0) return null;
  const order = [...nodes.keys()];
  const layer = new Map(order.map((id) => [id, 0]));
  for (let pass = 0; pass < order.length; pass++) {
    let moved = false;
    for (const { from, to } of edges) {
      const row = layer.get(from)! + 1;
      if (row > layer.get(to)! && row < order.length) {
        layer.set(to, row);
        moved = true;
      }
    }
    if (!moved) break; // arrows in a circle stop pushing each other down at the number of boxes
  }
  const fed = new Set(edges.map((edge) => edge.to));
  for (const id of order) {
    if (fed.has(id)) continue;
    const below = edges.filter((edge) => edge.from === id).map((edge) => layer.get(edge.to)!);
    if (below.length) layer.set(id, Math.min(...below) - 1);
  }
  /** Whether the flow ends at this box, and one box alone points at it. */
  const ends = (id: string) => !edges.some((edge) => edge.from === id) && edges.filter((edge) => edge.to === id).length === 1;
  const beside = new Map<string, string>();
  for (const id of order.filter(ends)) {
    const source = edges.find((edge) => edge.to === id)!.from;
    if (!edges.some((edge) => edge.from === source && !ends(edge.to))) continue; // nothing to stand aside for
    beside.set(id, source);
    layer.set(id, layer.get(source)!);
  }
  return {
    nodes: order.map((id) => {
      const node = nodes.get(id)!;
      return { id, lines: flowLines(node.label ?? id), layer: layer.get(id)!, group: node.group, beside: beside.get(id) ?? null };
    }),
    edges,
    groups,
  };
}

/** One BibTeX entry: its type and field names in lower case, its values as plain text. */
export interface BibEntry {
  type: string;
  key: string;
  fields: Record<string, string>;
}

/** Fields the exporter writes as they are; every other field is TeX-escaped. */
const BIB_VERBATIM = new Set(["doi", "url", "eprint"]);
const BIB_ESCAPES: Record<string, string> = {
  "\\textbackslash{}": "\\",
  "\\textasciicircum{}": "^",
  "\\textasciitilde{}": "~",
};

/** A TeX-escaped value as plain text: the exporter's escapes undone, and grouping braces dropped.
 * White space becomes one space; with `lines`, line breaks stay (an abstract's paragraphs). */
function bibText(value: string, lines = false): string {
  return value
    .replace(/\\text(?:backslash|asciicircum|asciitilde)\{\}|\\([{}&%$#_])|[{}]/g, (found, char?: string) => char ?? BIB_ESCAPES[found] ?? "")
    .replace(lines ? /[^\S\n]+/g : /\s+/g, " ")
    .replace(/ ?\n ?/g, "\n")
    .trim();
}

/**
 * The entries of a BibTeX file, in order: `@type{key, name = {value}, …}` with values in braces or
 * double quotes, or bare (a number). No entries when any part of the file cannot be read, so the
 * viewer shows the text and never a list with a reference missing.
 */
export function bibtex(source: string): BibEntry[] {
  const entries: BibEntry[] = [];
  let i = 0;
  const space = () => {
    while (i < source.length && /\s/.test(source[i])) i += 1;
  };
  const take = (pattern: RegExp): string | null => {
    pattern.lastIndex = i;
    const match = pattern.exec(source);
    if (!match) return null;
    i = pattern.lastIndex;
    return match[1] ?? match[0];
  };
  for (space(); i < source.length; space()) {
    const type = take(/@(\w+)\s*\{\s*/y);
    const key = type === null ? null : take(/([^,\s{}]+)\s*/y);
    if (type === null || key === null) return [];
    const fields: Record<string, string> = {};
    for (;;) {
      const comma = take(/,\s*/y);
      if (source[i] === "}") break;
      if (comma === null) return []; // a comma comes before every field
      const name = take(/(\w+)\s*=\s*/y);
      if (name === null) return [];
      let value: string;
      if (source[i] === "{") {
        const start = i + 1;
        let depth = 0;
        for (; i < source.length; i++) {
          if (source[i] === "\\") i += 1; // an escaped brace does not open or close
          else if (source[i] === "{") depth += 1;
          else if (source[i] === "}" && --depth === 0) break;
        }
        if (i >= source.length) return [];
        value = source.slice(start, i);
        i += 1;
      } else {
        const bare = take(/"((?:\\.|[^"\\])*)"/y) ?? take(/([^,}\s]+)/y);
        if (bare === null) return [];
        value = bare;
      }
      const field = name.toLowerCase();
      fields[field] = BIB_VERBATIM.has(field) ? value.trim() : bibText(value, field === "abstract");
      space();
    }
    i += 1;
    entries.push({ type: type.toLowerCase(), key, fields });
  }
  return entries;
}
