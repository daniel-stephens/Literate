// What the Review page shows, worked out from the review checkpoint's facts (core/views.py
// `_show_review`) and the library: the papers × questions grid, what needs the person, what still
// blocks approval, and where a quote sits in a page's text so it can be highlighted. Pure
// functions, so the page itself only draws.
import type { Paper } from "./api";

export type QuoteCheck = "exact" | "fuzzy" | "wrong_page" | "not_found";

export interface Question {
  id: string;
  text: string;
  answer_type: string;
  categories: string[];
}

export interface AnswerFact {
  paper_id: string;
  question_id: string;
  answer: string;
  found: boolean;
  quote: string | null;
  page: number | null;
  quote_check: QuoteCheck | null;
  by: string;
  verified_by: string | null;
  /** Whose answer stands: the agent's, or a person's (their own, or the agent's they verified). */
  source: "agent" | "person";
}

export interface ReviewCalibration {
  sample: string[];
  /** Sample papers with an agent answer no person has answered on this sample's line of versions. */
  unchecked: string[];
  /** Sample papers the agent has not answered yet. */
  unanswered: string[];
  compared: number;
  agreement: number | null;
  /** "paper question" pairs whose person's answer was given under another line of versions: it
   * stands, but was not blind on this sample, so the person answers it again (#268). */
  again: string[];
}

export interface ReviewFacts {
  questions: Question[];
  included: string[];
  answers: AnswerFact[];
  calibration: ReviewCalibration | null;
  /** "paper question" pairs whose agent answer a person must check. */
  checks_due: string[];
  /** Calibration papers nobody has answered yet, which the chat does not discuss (H5-12b). */
  chat_withheld: string[];
  notes: string[];
}

const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);

/** The review facts of a draft, with empty defaults for anything missing. */
export function reviewFacts(draft: Record<string, unknown> | null): ReviewFacts {
  const calibration = draft?.calibration as Partial<ReviewCalibration> | null | undefined;
  return {
    questions: list<Question>(draft?.questions),
    included: list<string>(draft?.included),
    answers: list<AnswerFact>(draft?.answers),
    calibration: calibration
      ? {
          sample: list<string>(calibration.sample),
          unchecked: list<string>(calibration.unchecked),
          unanswered: list<string>(calibration.unanswered),
          compared: calibration.compared ?? 0,
          agreement: calibration.agreement ?? null,
          again: list<string>(calibration.again),
        }
      : null,
    checks_due: list<string>(draft?.checks_due),
    chat_withheld: list<string>(draft?.chat_withheld),
    notes: list<string>(draft?.notes),
  };
}

export const FAILED: ReadonlySet<string> = new Set(["not_found", "wrong_page"]);

export interface Cell {
  question: Question;
  answer: AnswerFact | null;
  /** The person must check this answer: a failed quote check, the bundle's rule, or calibration. */
  needsYou: boolean;
  failed: boolean;
  /** A calibration answer of the agent's no person has checked: the page hides it until the person
   * has answered (or asks to see it), so the calibration compares two independent answers. */
  blind: boolean;
  /** A person's earlier answer to give again on the calibration sample: hidden like a blind one. */
  again: boolean;
}

export interface ReviewRow {
  paper: Paper;
  cells: Cell[];
  inSample: boolean;
  needsYou: boolean;
  failed: boolean;
  hasNote: boolean;
  /** The chat does not discuss this paper yet (`ReviewFacts.chat_withheld`). */
  chatWithheld: boolean;
}

/** One row per included paper, a cell per question: what needs the person first, then failed checks. */
export function reviewRows(papers: Paper[], facts: ReviewFacts): ReviewRow[] {
  const byId = new Map(papers.map((p) => [p.id, p]));
  const answers = new Map(facts.answers.map((a) => [`${a.paper_id} ${a.question_id}`, a]));
  const due = new Set(facts.checks_due);
  const sample = new Set(facts.calibration?.sample ?? []);
  const unchecked = new Set(facts.calibration?.unchecked ?? []);
  const again = new Set(facts.calibration?.again ?? []);
  const notes = new Set(facts.notes);
  const withheld = new Set(facts.chat_withheld);
  const rows = facts.included.map((id): ReviewRow => {
    const cells = facts.questions.map((question): Cell => {
      const key = `${id} ${question.id}`;
      const answer = answers.get(key) ?? null;
      const failed = answer !== null && FAILED.has(answer.quote_check ?? "");
      const calibrating = unchecked.has(id) && answer?.source === "agent";
      const redo = again.has(key);
      return {
        question,
        answer,
        failed,
        needsYou: due.has(key) || calibrating || redo,
        blind: calibrating || redo,
        again: redo,
      };
    });
    return {
      paper: byId.get(id) ?? { id, title: id },
      cells,
      inSample: sample.has(id),
      needsYou: cells.some((c) => c.needsYou),
      failed: cells.some((c) => c.failed),
      hasNote: notes.has(id),
      chatWithheld: withheld.has(id),
    };
  });
  return rows.sort(
    (x, y) =>
      Number(y.needsYou) - Number(x.needsYou) ||
      Number(y.failed) - Number(x.failed) ||
      x.paper.title.localeCompare(y.paper.title),
  );
}

/** The paper the Review workspace shows, which the chat is told about (H5-12). */
export interface PaperOnScreen {
  id: string;
  title: string;
  /** A calibration paper nobody has answered yet: the chat does not discuss it (rule 5). */
  withheld: boolean;
}

export type ReviewChip = "needs" | "failed" | "calibration" | "all";

export const REVIEW_CHIPS: { id: ReviewChip; label: string }[] = [
  { id: "needs", label: "Needs you" },
  { id: "failed", label: "Failed quote checks" },
  { id: "calibration", label: "Calibration" },
  { id: "all", label: "All" },
];

export function rowMatches(row: ReviewRow, chip: ReviewChip): boolean {
  if (chip === "needs") return row.needsYou;
  if (chip === "failed") return row.failed;
  if (chip === "calibration") return row.inSample;
  return true;
}

/** What a paper waits for, or who checked it, in a few words (the list of papers beside the paper). */
export interface PaperState {
  mark: "problem" | "needs" | "done" | "none";
  words: string;
}

/** A failed quote check of a hidden calibration answer is not told: the person answers first. */
export function paperState(row: ReviewRow): PaperState {
  const hidden = row.cells.filter((c) => c.blind);
  if (hidden.length > 0) return { mark: "needs", words: hidden.every((c) => c.again) ? "Calibration · answer again" : "Calibration · answer first" };
  const due = row.cells.filter((c) => c.needsYou);
  const failed = due.find((c) => c.failed)?.answer?.quote_check;
  if (failed) return { mark: "problem", words: `Quote: ${CHECK_WORDS[failed].toLowerCase()} · ${due.length} to check` };
  if (due.length > 0) return { mark: "needs", words: `${due.length} to check` };
  const answered = row.cells.filter((c) => c.answer !== null).length;
  if (answered === 0) return { mark: "none", words: "Not answered yet" };
  if (answered < row.cells.length) return { mark: "none", words: `${answered} of ${row.cells.length} answered` };
  const people = row.cells.map((c) => (c.answer?.source === "person" ? (c.answer.verified_by ?? c.answer.by) : null));
  const names = [...new Set(people.filter((p) => p !== null))];
  if (people.includes(null)) return { mark: "none", words: names.length === 0 ? "Answered by the agent" : `${people.filter((p) => p !== null).length} of ${people.length} checked` };
  return { mark: "done", words: `Checked by ${names.length > 2 ? `${names[0]} and ${names.length - 1} others` : names.join(" and ")}` };
}

/** The papers that need the person first, then the others, each by title. Whether a quote check
 * failed plays no part: a hidden answer's would show by its place. */
export function needsFirst(rows: ReviewRow[]): ReviewRow[] {
  return [...rows].sort(
    (x, y) => Number(y.needsYou) - Number(x.needsYou) || x.paper.title.localeCompare(y.paper.title) || x.paper.id.localeCompare(y.paper.id),
  );
}

export interface CellRef {
  paper: string;
  question: string;
}

/** The next cell after ``current`` (row by row, question by question) that needs the person. */
export function nextCell(rows: ReviewRow[], current: CellRef | null, skip: CellRef | null = current): CellRef | null {
  const flat = rows.flatMap((r) => r.cells.map((c) => ({ ref: { paper: r.paper.id, question: c.question.id }, cell: c })));
  if (flat.length === 0) return null;
  const same = (a: CellRef | null, b: CellRef) => a !== null && a.paper === b.paper && a.question === b.question;
  const found = flat.findIndex((f) => same(current, f.ref));
  const start = found < 0 ? flat.length - 1 : found; // not in the grid: begin with the first cell
  for (let step = 1; step <= flat.length; step += 1) {
    const item = flat[(start + step) % flat.length];
    if (item.cell.needsYou && !same(skip, item.ref)) return item.ref;
  }
  return null;
}

export interface ReviewReadiness {
  /** Included papers without an answer to every question. */
  unanswered: string[];
  /** Calibration sample papers not yet answered by the agent or checked by a person. */
  calibration: string[];
  /** Those of `calibration` the agent has answered: they wait for a person. */
  calibrationToCheck: string[];
  /** "paper question" answers a person must check. */
  due: string[];
  /** Every included paper has a person's answer to every question: the manual path can submit. */
  allByPerson: boolean;
  /** Nothing above is left: the review can be approved. */
  clear: boolean;
}

/** What still blocks approving the review (mirrors ProjectFlow._check_review_answers). */
export function reviewReadiness(rows: ReviewRow[], facts: ReviewFacts): ReviewReadiness {
  const agentFinal = facts.answers.some((a) => a.source === "agent");
  const cal = facts.calibration;
  const unanswered = rows.filter((r) => r.cells.some((c) => c.answer === null)).map((r) => r.paper.id);
  const calibrationToCheck = agentFinal && cal ? cal.unchecked : [];
  const calibration = agentFinal && cal ? [...cal.unanswered, ...calibrationToCheck] : [];
  return {
    unanswered,
    calibration,
    calibrationToCheck,
    due: facts.checks_due,
    clear: unanswered.length === 0 && calibration.length === 0 && facts.checks_due.length === 0,
    allByPerson: rows.length > 0 && rows.every((r) => r.cells.every((c) => c.answer?.source === "person")),
  };
}

export const CHECK_WORDS: Record<QuoteCheck, string> = {
  exact: "Exact",
  fuzzy: "Close match",
  wrong_page: "Wrong page",
  not_found: "Not found",
};

/** The report's own check (H13-10) has one more result: the paper has no text to look in. */
export const REPORT_CHECK_WORDS: Record<string, string> = { ...CHECK_WORDS, no_text: "No text to check" };

/** What a quote check means, for a person deciding whether to trust the answer. */
export const CHECK_HELP: Record<QuoteCheck, string> = {
  exact: "The quote is on the cited page, word for word.",
  fuzzy: "The quote is on the cited page with small differences (spacing, hyphens, a caption in between).",
  wrong_page: "The quote is in the paper, but on a page next to the one cited.",
  not_found: "The quote was not found on or next to the cited page. Check it before you trust the answer.",
};

// ---- finding a quote in a page ------------------------------------------------------------------

const FOLD: Record<string, string> = {
  "\u2018": "'",
  "\u2019": "'",
  "\u201c": '"',
  "\u201d": '"',
  "\u201e": '"',
  "\u201f": '"',
  "\u2010": "-",
  "\u2011": "-",
  "\u2012": "-",
  "\u2013": "-",
  "\u2014": "-",
  "\u2212": "-",
};
const WORD = /[\p{L}\p{N}_]/u;
const LETTER = /\p{L}/u;

/** ``text`` in the quote check's comparison form (core/quotes.py `normalise` then `_squash`), with
 * the original index of every character kept: NFKC (ligatures), curly quotes and dashes folded,
 * soft hyphens and whitespace dropped, a hyphen joining a word broken across a line dropped, and a
 * hyphen between a word character and a letter dropped (one before a digit stays: a sign, a
 * range). Lower case too, which the server does not do. It is also more lenient than the server
 * around a spaced hyphen ("word - another") and a dash at a line end, since neighbours are looked
 * at after whitespace goes; harmless, as the highlight is only a display (review of #252). */
function squash(text: string): { chars: string; at: number[] } {
  const kept: { ch: string; at: number; lineBreakAfter: boolean }[] = [];
  for (let i = 0; i < text.length; i += 1) {
    const raw = text[i];
    if (/\s/.test(raw)) {
      if (raw === "\n" && kept.length > 0) kept[kept.length - 1].lineBreakAfter = true;
      continue;
    }
    if (raw === "\u00ad") {
      kept.push({ ch: "-", at: i, lineBreakAfter: false }); // a soft hyphen at a line break joins words
      continue;
    }
    for (const ch of (FOLD[raw] ?? raw).normalize("NFKC").toLowerCase()) kept.push({ ch, at: i, lineBreakAfter: false });
  }
  let chars = "";
  const at: number[] = [];
  kept.forEach((item, index) => {
    if (item.ch === "-") {
      const before = kept[index - 1]?.ch ?? "";
      const after = kept[index + 1]?.ch ?? "";
      const soft = text[item.at] === "\u00ad";
      const joinsLine = item.lineBreakAfter && WORD.test(before) && WORD.test(after);
      if (soft || joinsLine || (WORD.test(before) && LETTER.test(after))) return;
    }
    chars += item.ch;
    at.push(item.at);
  });
  return { chars, at };
}

const ELLIPSIS = /\.{3,}|…/g;
const MIN_FRAGMENT = 4;

/** The pieces of a quote: framing ellipses dropped, split at inner ones (an elided quote). */
export function quoteFragments(quote: string): string[] {
  return quote
    .split(ELLIPSIS)
    .map((part) => part.trim())
    .filter((part) => squash(part).chars.length >= MIN_FRAGMENT);
}

/** Where ``quote`` is in ``text``: [start, end) ranges of the original text, one per fragment
 * found (spacing, case, ligatures and curly quotes ignored, as the quote check does). Empty when
 * no fragment is there. Display only: the server's quote check is the record. */
export function findQuote(text: string, quote: string): [number, number][] {
  const page = squash(text);
  const ranges: [number, number][] = [];
  let from = 0;
  for (const fragment of quoteFragments(quote)) {
    const wanted = squash(fragment).chars;
    let index = page.chars.indexOf(wanted, from);
    if (index < 0) index = page.chars.indexOf(wanted); // order is not checked
    if (index < 0) continue;
    ranges.push([page.at[index], page.at[index + wanted.length - 1] + 1]);
    from = index + wanted.length;
  }
  return ranges.sort((a, b) => a[0] - b[0]);
}

/** The page to show for a quote and where it is: the cited page first, then the pages next to it. */
export function locateQuote(
  pages: { page: number; text: string }[],
  quote: string,
  cited: number,
): { page: number; ranges: [number, number][] } | null {
  for (const number of [cited, cited - 1, cited + 1]) {
    const found = pages.find((p) => p.page === number);
    if (!found) continue;
    const ranges = findQuote(found.text, quote);
    if (ranges.length > 0) return { page: number, ranges };
  }
  return null;
}

/** ``text`` cut into plain and highlighted pieces by ``ranges`` (sorted, may overlap). */
export function pieces(text: string, ranges: [number, number][]): { text: string; mark: boolean }[] {
  const out: { text: string; mark: boolean }[] = [];
  let at = 0;
  for (const [start, end] of ranges) {
    const from = Math.max(start, at);
    if (from >= end) continue;
    if (from > at) out.push({ text: text.slice(at, from), mark: false });
    out.push({ text: text.slice(from, end), mark: true });
    at = end;
  }
  if (at < text.length) out.push({ text: text.slice(at), mark: false });
  return out;
}
