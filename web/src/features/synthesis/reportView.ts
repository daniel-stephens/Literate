// The synthesis report as data for the web app (H5-14). The report is Markdown written by
// render_report (src/literate/core/synthesis.py), so only its subset is read: `#`–`####` headings,
// paragraphs, `-` lists, pipe tables (the summary of findings, #1034), `**bold**`, `*italic*`, `[key]` and `[k1; k2]` citations, the entities
// `&amp;` `&lt;` `&gt;` and backslash escapes. Nothing becomes HTML: the page renders these pieces as
// React elements, so a title with `<script>` in it stays text.
//
// The Evidence and References sections are read in plain mode: only entities are decoded and only
// citation groups are found, because render_report copies quotes verbatim (a `*` or `\` in a quote
// from a PDF is not markup). Any bracket shaped like a key group, `[sic]` or `[12]` too, becomes a
// `cite` piece; the page links only the keys the server listed and shows the rest as written.

import { EVIDENCE_HEADING } from "./reportHeadings";

export type Inline =
  | { kind: "text"; text: string }
  | { kind: "strong"; children: Inline[] }
  | { kind: "em"; children: Inline[] }
  | { kind: "cite"; keys: string[] };

export type Block =
  | { kind: "heading"; level: number; inlines: Inline[] }
  | { kind: "para"; inlines: Inline[] }
  | { kind: "list"; items: Inline[][] }
  | { kind: "table"; head: Inline[][]; rows: Inline[][][] };

/** One answer of a cited paper, from the report's Evidence section. */
export interface EvidenceLine {
  question: string;
  answer: string | null;
  page: number | null;
  quote: string | null;
  check: string | null;
  source: string | null;
  /** The line as written, when it does not follow the usual form. */
  raw: string | null;
}

export interface Report {
  /** Everything before the Evidence section. */
  body: Block[];
  /** The Evidence and References sections: the page shows References; Evidence feeds `evidence`. */
  appendix: Block[];
  /** Each cited paper's answers, by citation key. */
  evidence: Record<string, EvidenceLine[]>;
}

const KEY_GROUP = /^[^\s;[\]]+(?:; [^\s;[\]]+)*$/;
const ESCAPABLE = /[\\`*_{}[\]()#+\-.!|>~=]/;

/** Undo the entities render_report writes; `&amp;` last so `&amp;lt;` stays `&lt;`. */
function decode(text: string): string {
  return text.replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&amp;", "&");
}

/** The inline pieces of one line. */
export function inlines(line: string, plain = false): Inline[] {
  const out: Inline[] = [];
  let text = "";
  const flush = () => {
    if (text) out.push({ kind: "text", text: decode(text) });
    text = "";
  };
  let i = 0;
  while (i < line.length) {
    const ch = line[i];
    if (!plain && ch === "\\" && i + 1 < line.length && ESCAPABLE.test(line[i + 1])) {
      text += line[i + 1];
      i += 2;
      continue;
    }
    if (!plain && line.startsWith("**", i)) {
      const end = line.indexOf("**", i + 2);
      if (end > i + 2) {
        flush();
        out.push({ kind: "strong", children: inlines(line.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if (!plain && ch === "*" && line[i + 1] !== "*") {
      const end = line.indexOf("*", i + 1);
      if (end > i + 1 && line[end + 1] !== "*") {
        flush();
        out.push({ kind: "em", children: inlines(line.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    if (ch === "[") {
      const end = line.indexOf("]", i + 1);
      const inside = end > i ? line.slice(i + 1, end) : "";
      if (inside && KEY_GROUP.test(inside)) {
        flush();
        out.push({ kind: "cite", keys: inside.split("; ") });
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

/** The line under a table's header, and the cells of one row. The report writer escapes every `|` in
 * a cell (`summary_of_findings`, core/certainty.py), so an unescaped one always parts two cells. */
const SEPARATOR = /^\|(-{3,}\|)+$/;
const cells = (line: string) => line.trim().slice(1, -1).split(/(?<!\\)\|/).map((cell) => cell.trim());

/** The blocks of a Markdown text: headings, paragraphs (one per run of lines), lists and tables; ``plain``
 * reads their text with entities and citations only (see the module comment). */
export function blocks(markdown: string, plain = false): Block[] {
  const out: Block[] = [];
  let para: string[] = [];
  let list: Inline[][] | null = null;
  const end = () => {
    if (para.length) out.push({ kind: "para", inlines: inlines(para.join(" "), plain) });
    if (list) out.push({ kind: "list", items: list });
    para = [];
    list = null;
  };
  const lines = markdown.split("\n");
  const row = (line: string) => cells(line).map((cell) => inlines(cell, plain));
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (!plain && line.startsWith("|") && SEPARATOR.test(lines[i + 1] ?? "")) {
      end();
      const head = row(line);
      const rows: Inline[][][] = [];
      for (i += 2; lines[i]?.startsWith("|"); i += 1) rows.push(row(lines[i]));
      i -= 1; // the loop steps past the last row
      out.push({ kind: "table", head, rows });
      continue;
    }
    const heading = /^(#{1,6}) (.*)$/.exec(line);
    if (heading) {
      end();
      out.push({ kind: "heading", level: heading[1].length, inlines: inlines(heading[2], plain) });
      continue;
    }
    const item = /^[-*] (.*)$/.exec(line);
    if (item) {
      if (para.length) end();
      list = list ?? [];
      list.push(inlines(item[1], plain));
      continue;
    }
    if (line.trim() === "") {
      end();
      continue;
    }
    if (list) end();
    para.push(line.trim());
  }
  end();
  return out;
}

/** Plain text of some inline pieces (citations as `[key]`). */
export function plainText(pieces: Inline[]): string {
  return pieces
    .map((p) => (p.kind === "text" ? p.text : p.kind === "cite" ? `[${p.keys.join("; ")}]` : plainText(p.children)))
    .join("");
}

const FOUND = /^(\S+): (.*) \(p\. (\d+): "(.*)"; quote check: ([\w-]+); (\w+)\)$/;
const NOT_REPORTED = /^(\S+): not reported \((\w+)\)$/;
const NO_ANSWER = /^(\S+): no answer$/;

/** Undo the one escape `_plain` (synthesis.py) adds at the start of a text: `\-0.3` → `-0.3`, `1\.` → `1.`.
 * Plain mode keeps every other backslash, since a verbatim quote may contain one. */
export function unescapeStart(text: string): string {
  return text.replace(/^\\([#\-*+=|`~])/, "$1").replace(/^(\d+)\\([.)])(?=\s|$)/, "$1$2");
}

/** One Evidence line, `Q1: answer (p. 3: "quote"; quote check: exact; agent)` and its variants. */
export function evidenceLine(text: string): EvidenceLine {
  const none = { answer: null, page: null, quote: null, check: null, source: null, raw: null };
  const found = FOUND.exec(text);
  if (found) {
    const [, question, answer, page, quote, check, source] = found;
    return {
      question,
      answer: unescapeStart(answer),
      page: Number(page),
      quote: unescapeStart(quote),
      check,
      source,
      raw: null,
    };
  }
  const missing = NOT_REPORTED.exec(text);
  if (missing) return { ...none, question: missing[1], source: missing[2] };
  const empty = NO_ANSWER.exec(text);
  if (empty) return { ...none, question: empty[1] };
  return { ...none, question: "", raw: text };
}

/** The report split into its body, its folded appendix and each cited paper's evidence. */
export function readReport(markdown: string): Report {
  const lines = markdown.split("\n");
  const start = lines.indexOf(`## ${EVIDENCE_HEADING}`);
  const body = blocks(start === -1 ? markdown : lines.slice(0, start).join("\n"));
  const appendix = start === -1 ? [] : blocks(lines.slice(start).join("\n"), true);
  const evidence: Record<string, EvidenceLine[]> = {};
  let key: string | null = null;
  for (const block of appendix) {
    if (block.kind === "heading") {
      const first = block.inlines[0];
      key = block.level === 3 && first?.kind === "cite" ? first.keys[0] : null;
    } else if (block.kind === "list" && key !== null) {
      evidence[key] = block.items.map((item) => evidenceLine(plainText(item)));
    }
  }
  return { body, appendix, evidence };
}
