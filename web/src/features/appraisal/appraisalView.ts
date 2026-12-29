// What the Appraisal page shows, worked out from the API's view of it: what needs the person, in
// which order, and in what words. Pure functions, so the page and its panels only draw.
import type { AppraisalCriterion, AppraisalEarlier, AppraisalGap, AppraisalRecord, AppraisalStudy, AppraisalTool } from "../../api";
import { CHECK_WORDS, type AnswerFact } from "../../reviewView";

const AGENT = "appraisal-agent";

/** A judgement is final once a person confirmed or made it. */
export const isOpen = (r: AppraisalRecord) => r.by === AGENT;
export const failed = (r: AppraisalRecord) => r.quote_check === "not_found" || r.quote_check === "wrong_page";
/** An item the agent left for the person stands in the grid as a record with no judgement. */
const GAP = "gap:";
export const isGap = (r: AppraisalRecord) => r.id.startsWith(GAP);

function gapRecord(study: AppraisalStudy, gap: AppraisalGap): AppraisalRecord {
  return {
    id: `${GAP}${study.study_id}:${gap.item_id}`,
    study_id: study.study_id,
    paper_id: study.primary_report,
    category: gap.category,
    item_id: gap.item_id,
    judgement: "",
    reason: gap.reason,
    quote: null,
    page: null,
    quote_check: null,
    by: AGENT,
    confirms: null,
    earlier: gap.earlier,
  };
}

/** The study with the items left for the person first among its judgements. */
export const withGaps = (study: AppraisalStudy): AppraisalStudy => ({
  ...study,
  judgements: [...(study.needs_person ?? []).map((g) => gapRecord(study, g)), ...study.judgements],
});

/** How soon a study needs the person: a failed quote, then an unquoted judgement, then the rest;
 * a study with nothing open last. */
function urgency(study: AppraisalStudy): number {
  const open = study.judgements.filter(isOpen);
  if (open.length === 0) return 3;
  if (open.some((r) => failed(r) || isGap(r))) return 0;
  return open.some((r) => r.quote === null) ? 1 : 2;
}

/** The studies that need the person soonest first; those alike keep the API's order. */
export const soonest = (studies: AppraisalStudy[]): AppraisalStudy[] => [...studies].sort((a, b) => urgency(a) - urgency(b));

/** What a study still waits for, or who judged it. */
export function studyState(study: AppraisalStudy): string {
  const left = study.judgements.filter(isOpen).length;
  if (study.judgements.length === 0) return "not appraised";
  if (left > 0) return `${left} to confirm`;
  const people = [...new Set(study.judgements.map((r) => r.by))];
  return `confirmed by ${people.length > 2 ? `${people[0]} and ${people.length - 1} others` : people.join(" and ")}`;
}

/** The mark and the words for a study in the list: a failed quote check first, then what is left. */
export function studyMark(study: AppraisalStudy): { mark: "problem" | "needs" | "done" | "none"; words: string } {
  const open = study.judgements.filter(isOpen);
  if (study.judgements.length === 0) return { mark: "none", words: studyState(study) };
  if (open.length === 0) return { mark: "done", words: studyState(study) };
  return open.some(failed) ? { mark: "problem", words: `Quote check failed · ${studyState(study)}` } : { mark: "needs", words: studyState(study) };
}

/** A study's judgements in the tool's own order, which a confirmation does not change. */
export function inToolOrder(tool: AppraisalTool, study: AppraisalStudy): AppraisalRecord[] {
  const place = new Map(toolItems(tool).map((c, i) => [c.id, i]));
  return [...study.judgements].sort((x, y) => (place.get(x.item_id) ?? place.size) - (place.get(y.item_id) ?? place.size));
}

/** Every item of the tool in its own order: screening questions, criteria, then each category's. */
export function toolItems(tool: AppraisalTool): AppraisalCriterion[] {
  return [...(tool.screening?.items ?? []), ...tool.criteria, ...tool.categories.flatMap((c) => c.criteria)];
}

/** A judgement by its study and its item. */
export interface Ref {
  study: string;
  item: string;
}

export interface OverrideInput {
  judgement: string;
  reason: string;
  quote: string | null;
  paper: string | null;
  page: number | null;
}

export const criterionOf = (tool: AppraisalTool, record: AppraisalRecord): AppraisalCriterion =>
  toolItems(tool).find((c) => c.id === record.item_id) ?? { id: record.item_id, text: "" };

/** All a cell stands for, in words: its tooltip and description. */
export function cellSays(r: AppraisalRecord, labels: Map<string, string>): string {
  if (isGap(r)) return "Needs you: the agent could not judge this";
  const quote = r.quote_check ? `quote: ${CHECK_WORDS[r.quote_check].toLowerCase()}` : r.quote === null ? "not reported" : "";
  return [labels.get(r.judgement) ?? r.judgement, quote, isOpen(r) ? "the agent's, not confirmed" : `by ${r.by}`].filter(Boolean).join(" · ");
}

/** The judgement as the paper's pane shows it, to find its quote: null in a report it does not cite. */
export function quoteFact(tool: AppraisalTool, record: AppraisalRecord, report: string): AnswerFact | null {
  if (report !== record.paper_id || isGap(record)) return null;
  return {
    paper_id: record.paper_id,
    question_id: record.item_id,
    answer: tool.answers.find((a) => a.id === record.judgement)?.label ?? record.judgement,
    found: record.quote !== null,
    quote: record.quote,
    page: record.page,
    quote_check: record.quote_check,
    by: record.by,
    verified_by: null,
    source: isOpen(record) ? "agent" : "person",
  };
}

/** A person's own judgement while it is being written. */
export interface OverrideDraft {
  judgement: string;
  reason: string;
  quote: string;
  page: number | null;
}

/** Whether the answer chosen in ``draft`` must carry a quote. */
export const needsQuote = (tool: AppraisalTool, draft: OverrideDraft | null): boolean =>
  tool.answers.find((a) => a.id === draft?.judgement)?.needs_quote ?? false;

/** Whether the person has typed or chosen anything of their own in ``draft``. */
export const isTyped = (draft: OverrideDraft | null): boolean => draft !== null && (draft.judgement !== "" || draft.reason.trim() !== "");

/** A draft that starts from what a person had decided before; ``page`` when that had none. */
export const draftOf = (earlier: AppraisalEarlier, page: number): OverrideDraft => ({
  judgement: earlier.judgement,
  reason: earlier.reason,
  quote: earlier.quote ?? "",
  page: earlier.page ?? page,
});
