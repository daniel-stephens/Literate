// What the Full text step of the Filter page shows (H8-3), worked out from `GET …/fulltext` and
// the library: one row per report sought, in the same shape as the title/abstract rows so the
// same paper table draws them, what still needs the person, and the counts in words. Pure
// functions, so the step itself only draws.
import type { FulltextCounts, FulltextReport, Paper } from "../../api";
import type { AgentDecision, PersonDecision, Row } from "./filterView";

/** The reason an exclusion names when no protocol criterion covers it (core/decisions.py OTHER). */
export const OTHER = "other";

export type Retrieval = FulltextReport["retrieval"];

export interface FulltextRow extends Row {
  retrieval: Retrieval;
  /** The id of the study the report belongs to, or its own id when unlinked. */
  study: string;
  /** The study's primary report now: not always the study's id, which stays when the primary
   * report is relinked to another study (#414). */
  primaryReport: string;
  /** The other reports of the same study (none when unlinked), also ones not listed here. */
  linked: string[];
  /** Titles of linked reports that are not rows here (not sought at full text), by id (#853). */
  unlisted?: Record<string, string>;
  /** Settled by its study's link: a report of its linked study was included by a person (this one
   * or another), so the server does not wait for this one (core/fulltext.py
   * ``every_report_settled``; #796). */
  settledByLink?: boolean;
  /** This report is its linked study's primary report. */
  primary: boolean;
}

const ORDER: Record<string, number> = { unsure: 0, include: 1, exclude: 2 };

/**
 * One row per report sought, in the server's order of the library, then sorted: what needs the
 * person first, then unsure, include, exclude, then by title.
 *
 * A report needs the person while it is not marked not retrieved and no person has settled it
 * (include or exclude), unless another report of its study was included by a person: that
 * mirrors the server's approval check (core/fulltext.py ``every_report_settled``).
 */
export function fulltextRows(reports: FulltextReport[], papers: Paper[]): FulltextRow[] {
  const byId = new Map(papers.map((p) => [p.id, p]));
  const members = new Map<string, string[]>();
  for (const r of reports) members.set(r.study, [...(members.get(r.study) ?? []), r.paper]);
  const personOf = (r: FulltextReport): PersonDecision | null =>
    r.final?.source === "person" ? (r.final.decision as PersonDecision) : null;
  const includedByPerson = new Set(
    reports.filter((r) => r.retrieval !== "not_retrieved" && personOf(r)?.decision === "include").map((r) => r.study),
  );
  const listed = new Set(reports.map((x) => x.paper));
  const rows = reports.map((r): FulltextRow => {
    const person = personOf(r);
    const agent = r.agent ? ({ checks: [], ...r.agent } as AgentDecision) : null;
    // the server's full list of the study's reports; older servers: those listed here (#853)
    const linked = (r.study_reports ?? members.get(r.study) ?? []).filter((id) => id !== r.paper);
    const unlisted = Object.fromEntries(
      linked.filter((id) => !listed.has(id)).map((id) => [id, byId.get(id)?.title ?? id]),
    );
    const gone = r.retrieval === "not_retrieved";
    const settled = person !== null && person.decision !== "unsure";
    const exempt = linked.length > 0 && includedByPerson.has(r.study);
    const final = gone ? null : (r.final?.decision.decision ?? null);
    return {
      paper: byId.get(r.paper) ?? { id: r.paper, title: r.paper },
      agent,
      person,
      inSample: false,
      inCheck: false,
      due: false,
      disagrees: agent !== null && person !== null && agent.decision !== person.decision,
      needsYou: !gone && !settled && !exempt,
      final,
      shown: final,
      retrieval: r.retrieval,
      study: r.study,
      primaryReport: r.primary_report ?? r.study,
      linked,
      unlisted,
      settledByLink: exempt,
      primary: linked.length > 0 && (r.primary_report ?? r.study) === r.paper,
    };
  });
  return rows.sort(
    (x, y) =>
      Number(y.needsYou) - Number(x.needsYou) ||
      (ORDER[x.shown ?? ""] ?? 3) - (ORDER[y.shown ?? ""] ?? 3) ||
      x.paper.title.localeCompare(y.paper.title),
  );
}

export type FulltextChip = "needs" | "waiting" | "not_retrieved" | "unsure" | "include" | "exclude" | "all";

export const FULLTEXT_CHIPS: { id: FulltextChip; label: string }[] = [
  { id: "needs", label: "Needs you" },
  { id: "waiting", label: "Waiting for the PDF" },
  { id: "not_retrieved", label: "Not retrieved" },
  { id: "unsure", label: "Unsure" },
  { id: "include", label: "Include" },
  { id: "exclude", label: "Exclude" },
  { id: "all", label: "All" },
];

/** Whether ``row`` shows under ``chip``. */
export function fulltextMatches(row: FulltextRow, chip: FulltextChip): boolean {
  switch (chip) {
    case "needs":
      return row.needsYou;
    case "waiting":
      return row.retrieval === "waiting";
    case "not_retrieved":
      return row.retrieval === "not_retrieved";
    case "all":
      return true;
    default:
      return row.shown === chip;
  }
}

/** The PRISMA 2020 full-text lines, in the flow diagram's order, with the reasons in words. */
export function countLines(counts: FulltextCounts, reasonText: (id: string) => string): { label: string; value: number }[] {
  return [
    { label: "Reports sought for retrieval", value: counts.sought },
    { label: "Reports not retrieved", value: counts.not_retrieved },
    { label: "Reports assessed for eligibility", value: counts.assessed },
    ...Object.entries(counts.excluded).map(([reason, value]) => ({ label: `Excluded: ${reasonText(reason)}`, value })),
    { label: "Reports included", value: counts.included_reports },
    { label: "Studies included", value: counts.included_studies },
  ];
}

/** What still blocks approving full text, one line each (mirrors the server's approval check). */
export function fulltextBlockers(rows: FulltextRow[]): string[] {
  const waiting = rows.filter((r) => r.needsYou && r.retrieval === "waiting").length;
  const open = rows.filter((r) => r.needsYou && r.retrieval !== "waiting").length;
  const reports = (n: number) => `${n} ${n === 1 ? "report" : "reports"}`;
  return [
    waiting > 0 && `${reports(waiting)} ${waiting === 1 ? "waits" : "wait"} for the PDF: upload it, or mark it not retrieved`,
    open > 0 && `${reports(open)} ${open === 1 ? "needs" : "need"} your decision (include or exclude)`,
  ].filter(Boolean) as string[];
}

/**
 * A key that changes whenever what the server says about a report changes (its retrieval, study,
 * links or decisions), so the report's panel starts afresh after a save: an open form closes and
 * its typed text goes. A failed save changes nothing, so what the person typed stays.
 */
export function rowVersion(row: FulltextRow): string {
  return JSON.stringify([row.paper.id, row.retrieval, row.study, row.primaryReport, row.linked, row.person, row.agent?.decision, row.agent?.reason]);
}
