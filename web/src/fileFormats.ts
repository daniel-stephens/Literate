// Reading the export files for the Downloads panel's viewer (H5-18). The exports are written by
// `src/literate/export/` and `src/literate/core/synthesis.py`, so only what they use is read:
// Markdown headings, paragraphs, `-` and numbered lists, pipe tables, fenced code blocks, inline code,
// `**bold**`, `*italic*`, `[text](target "title")` links, backslash escapes and the entities `&amp;`
// `&lt;` `&gt;` `&quot;`; CSV as RFC 4180 writes it; and BibTeX as
// `src/literate/export/citations.py` writes it (H9-1b). Nothing becomes HTML: the viewer renders
// these pieces as React elements, so a `<script>` in a file stays text.

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "strong"; children: Inline[] }
  | { kind: "em"; children: Inline[] }
  /** A link's target is a path inside the project folder, not a page: only its text and title show. */
  | { kind: "link"; children: Inline[]; title: string | null };

export type Block =
  | { kind: "heading"; level: number; inlines: Inline[] }
  | { kind: "para"; inlines: Inline[] }
  | { kind: "list"; ordered: boolean; items: Inline[][] }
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
      const link = /^\[((?:\\.|[^\]\\])*)\]\(([^)\s]*)(?:\s+"([^"]*)")?\)/.exec(rest);
      if (link) {
        flush();
        out.push({ kind: "link", children: inlines(link[1]), title: link[3] ?? null });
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

/** The blocks of a Markdown file. */
export function markdown(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const end = () => {
    if (para.length) out.push({ kind: "para", inlines: inlines(para.join(" ")) });
    if (list) out.push({ kind: "list", ordered: list.ordered, items: list.items.map(inlines) });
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
    const item = /^(?:([-*])|(\d+)\.) (.*)$/.exec(line);
    if (item) {
      const ordered = item[2] !== undefined;
      if (para.length || (list && list.ordered !== ordered)) end();
      list = list ?? { ordered, items: [] };
      list.items.push(item[3]);
      continue;
    }
    if (line.trim() === "") {
      end();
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
