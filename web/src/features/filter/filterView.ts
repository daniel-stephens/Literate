// What the Filter page shows, worked out from the filter checkpoint's facts (core/views.py
// `_show_filter`) and the library: one row per paper, what needs the person, and what still
// blocks approval. Pure functions, so the page itself only draws.
import type { Paper } from "../../api";

export type DecisionValue = "include" | "exclude" | "unsure";
export type Verdict = "met" | "not_met" | "unclear";

export interface Criterion {
  id: string;
  kind: "inclusion" | "exclusion";
  text: string;
}

export interface CriterionCheck {
  id: string;
  verdict: Verdict;
  reason: string;
}

export interface AgentDecision {
  paper_id: string;
  decision: DecisionValue;
  criterion: string;
  confidence: number;
  reason: string;
  checks: CriterionCheck[];
}

/** The longest note a person may keep with a decision or on the screening (core MAX_DECISION_NOTE). */
export const MAX_NOTE = 2000;

export interface PersonDecision {
  paper_id: string;
  decision: DecisionValue;
  criterion: string;
  reason: string;
  by: string;
  /** The person's own thinking on the paper, for the screening guide (H3-4). */
  note?: string | null;
}

export interface Calibration {
  sample: string[];
  labelled: string[];
  screened: string[];
  n: number;
  agreement: number | null;
  kappa: number | null;
  disagreements: { paper_id: string; agent: DecisionValue; human: DecisionValue }[];
}

/** A recorded blind check (H3-6). */
export interface CheckResult {
  papers: string[];
  n: number;
  agreement: number | null;
  kappa: number | null;
  passed: boolean;
  accepted: string | null;
}

/** Where the blind check stands (``check`` in the filter draft), once the sample is labelled. */
export interface BlindCheckFact {
  status: "pending" | "passed" | "failed" | "accepted" | "none";
  papers: string[];
  latest: CheckResult | null;
}

export interface FilterFacts {
  criteria: Criterion[];
  decisions: AgentDecision[];
  human_decisions: PersonDecision[];
  calibration: Calibration;
  checks_due: string[];
  check: BlindCheckFact | null;
  /** Papers whose agent verdict the server withholds until the person decides (H3-6, H8-4). */
  hidden: string[];
  /** The miss-rate check of the current screening, once a person drew a sample (H13-9). */
  miss_rate: MissRateFact | null;
}

/** A miss-rate check as the server sends it (``MissRate.view`` of core/miss_rate.py). */
export interface MissRateFact {
  by: string;
  draws: number;
  sample: string[];
  population: number;
  checked: string[];
  misses: string[];
  checkers: string[];
  unchecked_excludes: number;
  included: number;
  found_unsure: number;
  rate: number | null;
  rate_low: number | null;
  rate_high: number | null;
  recall: number | null;
  recall_low: number | null;
  recall_high: number | null;
  complete: boolean;
  remaining: string[];
}

/** The filter facts of a draft, with empty defaults for anything missing. */
export function filterFacts(draft: Record<string, unknown> | null): FilterFacts {
  const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);
  const calibration = (draft?.calibration ?? {}) as Partial<Calibration>;
  return {
    criteria: list<Criterion>(draft?.criteria),
    decisions: list<AgentDecision>(draft?.decisions),
    human_decisions: list<PersonDecision>(draft?.human_decisions),
    calibration: {
      sample: list<string>(calibration.sample),
      labelled: list<string>(calibration.labelled),
      screened: list<string>(calibration.screened),
      n: calibration.n ?? 0,
      agreement: calibration.agreement ?? null,
      kappa: calibration.kappa ?? null,
      disagreements: list(calibration.disagreements),
    },
    checks_due: list<string>(draft?.checks_due),
    check: (draft?.check as BlindCheckFact | undefined) ?? null,
    hidden: list<string>(draft?.hidden),
    miss_rate: (draft?.miss_rate as MissRateFact | undefined) ?? null,
  };
}

export interface Row {
  paper: Paper;
  agent: AgentDecision | null;
  person: PersonDecision | null;
  /** In the calibration sample: the person labels it before the agent's verdict counts. */
  inSample: boolean;
  /** A paper of a pending blind check (H3-6): labelled before the agent's verdict is shown. */
  inCheck: boolean;
  /** The bundle says a person must check the agent's decision, and nobody has. */
  due: boolean;
  /** Labelled by both, differently. */
  disagrees: boolean;
  /** Something here waits for the person: a calibration label or a check. */
  needsYou: boolean;
  /** The decision that stands: the person's, else the agent's. */
  final: DecisionValue | null;
  /** The decision the page may show: ``final``, except none while the agent's verdict is hidden
   * (an unlabelled calibration paper), so neither the chips nor the order give it away. */
  shown: DecisionValue | null;
}

const ORDER: Record<string, number> = { unsure: 0, include: 1, exclude: 2 };

/** One row per library paper: what waits for the person first, then unsure, include, exclude.
 * With ``blindAll`` (a two-reviewer review, H8-4) every paper without the person's decision needs
 * them, since each must be decided blind. */
export function filterRows(papers: Paper[], facts: FilterFacts, blindAll = false): Row[] {
  const agent = new Map(facts.decisions.map((d) => [d.paper_id, d]));
  const person = new Map(facts.human_decisions.map((d) => [d.paper_id, d]));
  const sample = new Set(facts.calibration.sample);
  const due = new Set(facts.checks_due);
  const check = new Set(facts.check?.status === "pending" ? facts.check.papers : []);
  const rows = papers.map((paper): Row => {
    const a = agent.get(paper.id) ?? null;
    const p = person.get(paper.id) ?? null;
    const inSample = sample.has(paper.id);
    const isDue = due.has(paper.id);
    const inCheck = check.has(paper.id);
    const final = p?.decision ?? a?.decision ?? null;
    const hidden = (inSample || inCheck) && p === null && a !== null;
    return {
      paper,
      agent: a,
      person: p,
      inSample,
      inCheck,
      due: isDue,
      disagrees: a !== null && p !== null && a.decision !== p.decision,
      needsYou: ((inSample || inCheck || blindAll) && p === null) || isDue,
      final,
      shown: hidden ? null : final,
    };
  });
  return rows.sort(
    (x, y) =>
      Number(y.needsYou) - Number(x.needsYou) ||
      (ORDER[x.shown ?? ""] ?? 3) - (ORDER[y.shown ?? ""] ?? 3) ||
      x.paper.title.localeCompare(y.paper.title),
  );
}

export type Chip = "needs" | "calibration" | "unsure" | "include" | "exclude" | "all";

export const CHIPS: { id: Chip; label: string }[] = [
  { id: "needs", label: "Needs you" },
  { id: "calibration", label: "Calibration" },
  { id: "unsure", label: "Unsure" },
  { id: "include", label: "Include" },
  { id: "exclude", label: "Exclude" },
  { id: "all", label: "All" },
];

/** Whether ``row`` shows under ``chip``. */
export function matches(row: Row, chip: Chip): boolean {
  switch (chip) {
    case "needs":
      return row.needsYou;
    case "calibration":
      return row.inSample;
    case "all":
      return true;
    default:
      return row.shown === chip; // a hidden verdict is in no decision chip
  }
}

/** Whether the agent's verdict is hidden: a calibration paper the person has not labelled yet. */
export function blind(row: Row): boolean {
  return (row.inSample || row.inCheck) && row.person === null && row.agent !== null;
}

/** The next row after ``current`` that needs the person, wrapping round; null when none does. */
export function nextNeeding(rows: Row[], current: string | null, skip: string | null = current): string | null {
  const found = rows.findIndex((r) => r.paper.id === current);
  const start = found < 0 ? rows.length - 1 : found; // not in the list: begin with the first row
  for (let step = 1; step <= rows.length; step += 1) {
    const row = rows[(start + step) % rows.length];
    if (row.needsYou && row.paper.id !== skip) return row.paper.id;
  }
  return null;
}

export interface Readiness {
  /** Calibration papers without the person's label (the agent runs only once there are none). */
  unlabelled: string[];
  /** Calibration papers that block approval: missing the person's label or the agent's decision. */
  calibration: string[];
  /** Papers with no decision from anyone. */
  undecided: string[];
  /** Agent decisions a person must still check. */
  due: string[];
  /** Every paper has the person's own decision: the manual path can submit. */
  allByPerson: boolean;
}

/** What still blocks approving the screening (mirrors ProjectFlow._check_filter). */
export function readiness(rows: Row[], facts: FilterFacts): Readiness {
  const agentScreened = facts.decisions.length > 0; // a screening by people alone needs no calibration
  // the server's own lists (calibration_report), so the page follows its definition
  const labelled = new Set(facts.calibration.labelled);
  const screened = new Set(facts.calibration.screened);
  const sample = facts.calibration.sample;
  return {
    unlabelled: sample.filter((p) => !labelled.has(p)),
    calibration: rows.length > 0 && agentScreened ? sample.filter((p) => !labelled.has(p) || !screened.has(p)) : [],
    undecided: rows.filter((r) => r.final === null).map((r) => r.paper.id),
    due: facts.checks_due,
    allByPerson: rows.length > 0 && rows.every((r) => r.person !== null),
  };
}

/** Landis and Koch's (1977) words for a kappa. */
export function kappaWords(kappa: number | null): string {
  if (kappa === null) return "not defined: one side gave the same answer every time";
  if (kappa < 0) return "poor";
  if (kappa <= 0.2) return "slight";
  if (kappa <= 0.4) return "fair";
  if (kappa <= 0.6) return "moderate";
  if (kappa <= 0.8) return "substantial";
  return "almost perfect";
}

/** The criterion a person's decision rests on, as the API takes it: ids joined, or "manual". */
export function criterionValue(ids: string[]): string {
  return ids.length > 0 ? ids.join(",") : "manual";
}

/** The ids in a recorded criterion ("I1,E2", or "manual" for none). */
export function criterionIds(value: string): string[] {
  return value === "manual" ? [] : value.split(",").map((part) => part.trim()).filter(Boolean);
}

/** A confirmation is recorded as the agent's reason prefixed "confirmed: " (core/decisions.py). */
export function isConfirmation(decision: PersonDecision): boolean {
  return decision.reason.startsWith("confirmed: ");
}

export const DECISION_WORDS: Record<DecisionValue, string> = {
  include: "Include",
  exclude: "Exclude",
  unsure: "Unsure",
};

export const VERDICT_WORDS: Record<Verdict, string> = { met: "Met", not_met: "Not met", unclear: "Unclear" };
