// Readers for the report files the Synthesis page previews (ReportsPanel): Markdown with tables and
// fenced code, Mermaid flowcharts (the PRISMA diagram), BibTeX entries and CSV. Each returns plain
// data; FileViews.tsx draws it as React elements, so nothing in a file ever becomes HTML.

// ---- Markdown -----------------------------------------------------------------------------------

export type MdInline =
  | { kind: "text"; text: string }
  | { kind: "strong"; children: MdInline[] }
  | { kind: "em"; children: MdInline[] }
  | { kind: "code"; text: string }
  | { kind: "link"; href: string; children: MdInline[] }
  | { kind: "br" };

export type MdBlock =
  | { kind: "heading"; level: number; inlines: MdInline[] }
  | { kind: "para"; inlines: MdInline[] }
  | { kind: "list"; ordered: boolean; items: MdInline[][] }
  | { kind: "quote"; inlines: MdInline[] }
  | { kind: "table"; header: MdInline[][]; rows: MdInline[][][] }
  | { kind: "code"; lang: string; text: string };

const ESCAPABLE = /[\\`*_{}[\]()#+\-.!|>~=<]/;

/** The inline pieces of some Markdown text: `**bold**`, `*em*`, `` `code` ``, `[text](url)`,
 * `<br/>` and backslash escapes. */
export function mdInlines(text: string): MdInline[] {
  const out: MdInline[] = [];
  let plain = "";
  const flush = () => {
    if (plain) out.push({ kind: "text", text: plain });
    plain = "";
  };
  let i = 0;
  while (i < text.length) {
    const c = text[i];
    const rest = text.slice(i);
    if (c === "\\" && i + 1 < text.length && ESCAPABLE.test(text[i + 1])) {
      plain += text[i + 1];
      i += 2;
      continue;
    }
    const br = /^<br\s*\/?>/i.exec(rest);
    if (br) {
      flush();
      out.push({ kind: "br" });
      i += br[0].length;
      continue;
    }
    if (c === "`") {
      const end = text.indexOf("`", i + 1);
      if (end > i) {
        flush();
        out.push({ kind: "code", text: text.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }
    if (rest.startsWith("**")) {
      const end = text.indexOf("**", i + 2);
      if (end > i + 2) {
        flush();
        out.push({ kind: "strong", children: mdInlines(text.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if ((c === "*" || c === "_") && text[i + 1] !== " ") {
      const end = text.indexOf(c, i + 1);
      if (end > i + 1 && text[end - 1] !== " ") {
        flush();
        out.push({ kind: "em", children: mdInlines(text.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    if (c === "[") {
      const link = /^\[([^\]]*)\]\(([^)\s]+)\)/.exec(rest);
      if (link) {
        flush();
        out.push({ kind: "link", href: link[2], children: mdInlines(link[1]) });
        i += link[0].length;
        continue;
      }
    }
    plain += c;
    i += 1;
  }
  flush();
  return out.map((piece) => (piece.kind === "text" ? { ...piece, text: decode(piece.text) } : piece));
}

function decode(text: string): string {
  return text.replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&quot;", '"').replaceAll("&amp;", "&");
}

/** The cells of one pipe-table row; ``\|`` is a bar inside a cell. */
export function tableCells(line: string): string[] {
  let body = line.trim();
  if (body.startsWith("|")) body = body.slice(1);
  if (body.endsWith("|") && !body.endsWith("\\|")) body = body.slice(0, -1);
  const cells: string[] = [];
  let cell = "";
  for (let i = 0; i < body.length; i += 1) {
    if (body[i] === "\\" && i + 1 < body.length) {
      cell += body[i] + body[i + 1]; // kept for mdInlines, which reads the escape
      i += 1;
    } else if (body[i] === "|") {
      cells.push(cell.trim());
      cell = "";
    } else cell += body[i];
  }
  cells.push(cell.trim());
  return cells;
}

const TABLE_RULE = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;

/** The blocks of a Markdown text. */
export function mdBlocks(markdown: string): MdBlock[] {
  const lines = markdown.replaceAll("\r\n", "\n").split("\n");
  const out: MdBlock[] = [];
  let para: string[] = [];
  const endPara = () => {
    if (para.length) out.push({ kind: "para", inlines: mdInlines(para.join(" ")) });
    para = [];
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = /^\s*```\s*([\w-]*)\s*$/.exec(line);
    if (fence) {
      endPara();
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) body.push(lines[i++]);
      out.push({ kind: "code", lang: fence[1].toLowerCase(), text: body.join("\n") });
      i += 1;
      continue;
    }
    const heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (heading) {
      endPara();
      out.push({ kind: "heading", level: heading[1].length, inlines: mdInlines(heading[2]) });
      i += 1;
      continue;
    }
    if (line.trim().startsWith("|") && i + 1 < lines.length && TABLE_RULE.test(lines[i + 1])) {
      endPara();
      const header = tableCells(line).map(mdInlines);
      const rows: MdInline[][][] = [];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) rows.push(tableCells(lines[i++]).map(mdInlines));
      out.push({ kind: "table", header, rows });
      continue;
    }
    const item = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(line);
    if (item) {
      endPara();
      const ordered = /\d/.test(item[1]);
      const items: MdInline[][] = [];
      while (i < lines.length) {
        const next = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(lines[i]);
        if (next && /\d/.test(next[1]) === ordered) {
          items.push(mdInlines(next[2]));
          i += 1;
        } else if (lines[i].startsWith("  ") && lines[i].trim() && items.length) {
          items[items.length - 1].push({ kind: "text", text: " " }, ...mdInlines(lines[i].trim()));
          i += 1;
        } else break;
      }
      out.push({ kind: "list", ordered, items });
      continue;
    }
    const quote = /^\s*>\s?(.*)$/.exec(line);
    if (quote) {
      endPara();
      const body: string[] = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ""));
      out.push({ kind: "quote", inlines: mdInlines(body.join(" ")) });
      continue;
    }
    if (line.trim() === "") endPara();
    else para.push(line.trim());
    i += 1;
  }
  endPara();
  return out;
}

// ---- Mermaid flowcharts -------------------------------------------------------------------------

export interface FlowNode {
  id: string;
  /** The label's lines (``<br/>`` splits them). */
  lines: string[];
  /** Its row: the longest path to it from a node nothing points at. */
  layer: number;
}

export interface Flow {
  nodes: FlowNode[];
  edges: { from: string; to: string }[];
}

const NODE = /([A-Za-z_][\w-]*)\s*(?:\[\s*"([^"]*)"\s*\]|\[([^\]]*)\]|\(\s*"([^"]*)"\s*\)|\(([^)]*)\)|\{\s*"([^"]*)"\s*\}|\{([^}]*)\})?/;

/** A Mermaid ``flowchart``/``graph`` as nodes in rows and edges; ``null`` for anything else. */
export function readFlowchart(source: string): Flow | null {
  const lines = source.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("%%"));
  if (!lines.length || !/^(flowchart|graph)\b/.test(lines[0])) return null;
  const labels = new Map<string, string>();
  const order: string[] = [];
  const edges: { from: string; to: string }[] = [];
  const see = (match: RegExpExecArray) => {
    const id = match[1];
    const label = match.slice(2).find((g) => g !== undefined);
    if (!labels.has(id)) order.push(id);
    if (label !== undefined || !labels.has(id)) labels.set(id, label ?? labels.get(id) ?? id);
  };
  for (const line of lines.slice(1)) {
    const parts = line.split(/\s*(?:-->|---|==>|-\.->)(?:\|[^|]*\|)?\s*/);
    const seen: string[] = [];
    for (const part of parts) {
      const match = NODE.exec(part);
      if (!match) continue;
      see(match);
      seen.push(match[1]);
    }
    for (let k = 1; k < seen.length; k += 1) edges.push({ from: seen[k - 1], to: seen[k] });
  }
  const layer = new Map<string, number>(order.map((id) => [id, 0]));
  for (let pass = 0; pass < order.length; pass += 1) {
    let moved = false;
    for (const { from, to } of edges) {
      const want = (layer.get(from) ?? 0) + 1;
      if (want > (layer.get(to) ?? 0) && want < order.length) {
        layer.set(to, want);
        moved = true;
      }
    }
    if (!moved) break; // a cycle stops growing at the node count
  }
  // a start box sits in the row just above the first box it feeds (citation searching beside
  // duplicates removed, not at the top where its arrow would cross that box)
  const fed = new Set(edges.map((e) => e.to));
  for (const id of order) {
    if (fed.has(id)) continue;
    const below = edges.filter((e) => e.from === id).map((e) => layer.get(e.to) ?? 0);
    if (below.length) layer.set(id, Math.max(layer.get(id) ?? 0, Math.min(...below) - 1));
  }
  return {
    nodes: order.map((id) => ({ id, layer: layer.get(id) ?? 0, lines: (labels.get(id) ?? id).split(/<br\s*\/?>/i).map(decode) })),
    edges,
  };
}

// ---- PRISMA counts ------------------------------------------------------------------------------

/** The PRISMA flow of ``prisma.json`` as a flowchart: the boxes ``prisma.md`` draws. */
export function prismaFlow(counts: unknown): Flow | null {
  const c = counts as {
    identification?: Record<string, unknown>;
    screening?: Record<string, unknown> & { excluded_by_criterion?: Record<string, number> };
    inclusion?: Record<string, unknown>;
  };
  if (!c || typeof c !== "object" || !c.identification || !c.screening || !c.inclusion) return null;
  const n = (v: unknown) => (typeof v === "number" ? v : 0);
  const { identification: id, screening: s, inclusion: inc } = c;
  const why = Object.entries(s.excluded_by_criterion ?? {}).map(([k, v]) => `${k}: ${v}`);
  const source = [
    "flowchart TD",
    `db["Records from databases (n = ${n(id.records_from_databases)})"]`,
    `up["Records uploaded (n = ${n(id.records_from_uploads)})"]`,
    `cs["Records from citation searching (n = ${n(id.records_from_citation_searching)})"]`,
    `dup["Duplicates removed (n = ${n(id.duplicates_removed)})"]`,
    `scr["Records screened (n = ${n(s.screened)})"]`,
    `exc["Records excluded (n = ${n(s.excluded)})${why.map((w) => `<br/>${w}`).join("")}"]`,
    `uns["Unsure (n = ${n(s.unsure)})"]`,
    `nr["Reports not retrieved (n = ${n(inc.not_retrieved)})"]`,
    `inc["Studies included (n = ${n(inc.included)})<br/>with answers: ${n(inc.with_answers)}"]`,
    "db --> dup",
    "up --> dup",
    "dup --> scr",
    "cs --> scr",
    "scr --> exc",
    "scr --> uns",
    "scr --> inc",
    "inc --> nr",
  ].join("\n");
  return readFlowchart(source);
}

/** Every number in a JSON value, with its dotted path: ``screening.excluded`` → 1. */
export function jsonFacts(value: unknown, path = ""): { path: string; value: string }[] {
  if (value === null || typeof value !== "object") return path ? [{ path, value: JSON.stringify(value) }] : [];
  if (Array.isArray(value)) {
    if (value.every((v) => v === null || typeof v !== "object")) return [{ path, value: value.length ? value.join(", ") : "none" }];
    return value.flatMap((v, i) => jsonFacts(v, `${path}[${i}]`));
  }
  return Object.entries(value).flatMap(([k, v]) => jsonFacts(v, path ? `${path}.${k}` : k));
}

// ---- BibTeX -------------------------------------------------------------------------------------

export interface BibEntry {
  type: string;
  key: string;
  fields: Record<string, string>;
}

/** The entries of a BibTeX text; field values lose their outer braces or quotes and the LaTeX
 * escapes ``\%`` ``\&`` ``\_`` ``\$`` ``\#``. */
export function readBibtex(text: string): BibEntry[] {
  const entries: BibEntry[] = [];
  const head = /@(\w+)\s*\{\s*([^,\s]*)\s*,/g;
  let match: RegExpExecArray | null;
  while ((match = head.exec(text))) {
    const fields: Record<string, string> = {};
    let i = head.lastIndex;
    let depth = 1;
    let body = "";
    for (; i < text.length && depth > 0; i += 1) {
      if (text[i] === "{") depth += 1;
      else if (text[i] === "}") depth -= 1;
      if (depth > 0) body += text[i];
    }
    head.lastIndex = i;
    const field = /(\w+)\s*=\s*/g;
    let f: RegExpExecArray | null;
    while ((f = field.exec(body))) {
      let j = field.lastIndex;
      let value = "";
      if (body[j] === "{") {
        let d = 0;
        for (; j < body.length; j += 1) {
          if (body[j] === "{") d += 1;
          else if (body[j] === "}") d -= 1;
          value += body[j];
          if (d === 0) break;
        }
        value = value.slice(1, -1);
      } else if (body[j] === '"') {
        const end = body.indexOf('"', j + 1);
        value = body.slice(j + 1, end < 0 ? body.length : end);
        j = end < 0 ? body.length : end;
      } else {
        const end = /[,}\n]/.exec(body.slice(j));
        value = body.slice(j, end ? j + end.index : body.length).trim();
        j += value.length;
      }
      field.lastIndex = j + 1;
      fields[f[1].toLowerCase()] = value
        .replace(/\\([%&_$#])/g, "$1")
        .replace(/[{}]/g, "")
        .replace(/\s+/g, " ")
        .trim();
    }
    entries.push({ type: match[1].toLowerCase(), key: match[2], fields });
  }
  return entries;
}

// ---- CSV ----------------------------------------------------------------------------------------

/** The rows of a CSV text (RFC 4180: quoted fields, doubled quotes, line breaks inside quotes). */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') {
        field += '"';
        i += 1;
      } else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"' && field === "") quoted = true;
    else if (c === ",") {
      row.push(field);
      field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i += 1;
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else field += c;
  }
  if (field !== "" || row.length > 0) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

/** A column name as words: ``criterion_text`` → ``Criterion text``. */
export function columnLabel(name: string): string {
  const words = name.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : name;
}
