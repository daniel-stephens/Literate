// The Paper flow panel (redesign step 6, #1021), opened from the progress strip: every count of
// GET /flow (#965) with the papers it counts, the full-text exclusions by reason, and what is left
// to check or confirm straight from the gates' own lists, so it can never disagree with Approve.
// A null count is a verdict the person may not see yet: it says so, never 0.
import { useEffect, useRef, useState, type RefObject } from "react";
import { api, type FlowIds, type ReviewFlow } from "../../api";
import Dialog from "../../components/Dialog";
import { useVisibleRows } from "../../components/visibleRows";
import { useLoad } from "../../data/useLoad";

/** One row of the panel: a count, its words, and the ids it opens (none for a count of nothing). */
export interface FlowRow {
  key: string;
  label: string;
  /** The number, or "hidden" while a blind verdict would show through it. */
  count: number | "hidden";
  ids: string[];
  /** Study ids (appraisal), shown by their primary report's title. */
  studies?: boolean;
  /** A word under the row: why a total does not add up, or what a gate is. */
  note?: string;
}

/** A group of rows under a heading: a stage of the review. */
export interface FlowSection {
  title: string;
  rows: FlowRow[];
}

const HIDDEN = "Hidden until you've decided: in blind screening no count may show another's verdict.";

const row = (key: string, label: string, ids: FlowIds, extra: Partial<FlowRow> = {}): FlowRow => ({
  key,
  label,
  count: ids.count,
  ids: ids.ids,
  ...extra,
});

/** The panel's sections for `flow`: the steps the review has reached, each count with its ids. */
export function flowSections(flow: ReviewFlow): FlowSection[] {
  const sections: FlowSection[] = [];
  const ta = flow.title_abstract;
  sections.push({
    title: "Title and abstract",
    rows: [
      row("library", "in the library", flow.library, {
        note:
          flow.duplicates_removed > 0
            ? `${flow.duplicates_removed} ${flow.duplicates_removed === 1 ? "duplicate" : "duplicates"} removed before screening`
            : undefined,
      }),
      row("screened", "screened", ta.screened),
      ta.excluded === null
        ? { key: "ta-excluded", label: "excluded", count: "hidden", ids: [], note: HIDDEN }
        : row("ta-excluded", "excluded", ta.excluded),
      row("ta-left", "left to screen", ta.left),
    ],
  });
  const ft = flow.full_text;
  if (ft !== null) {
    const rows: FlowRow[] = [
      row("sought", "sought", ft.sought),
      row("not-retrieved", "not retrieved", ft.not_retrieved),
      row("read", "read in full", ft.read),
    ];
    if (ft.excluded === null) rows.push({ key: "ft-excluded", label: "excluded", count: "hidden", ids: [], note: HIDDEN });
    else for (const reason of ft.excluded) rows.push(row(`ft-${reason.reason}`, `excluded: ${reason.text}`, reason));
    rows.push(row("ft-left", "left to decide", ft.left));
    sections.push({ title: "Full text", rows });
  }
  if (flow.included !== null) sections.push({ title: "Included", rows: [row("included", "included: the final set", flow.included)] });
  const review = flow.review;
  if (review !== null) {
    const spot = review.checks === "spot";
    sections.push({
      title: "Review",
      rows: [
        row("answered", "answered by the agent", review.answered),
        row("checked", "checked by a person", review.checked),
        row("left-to-answer", "left to answer", review.left_to_answer),
        row("left-to-check", "left to check before approval", review.left_to_check, {
          note: spot
            ? "A spot check: a person checks the calibration sample and failed quotes only, so checked and left to check do not add up to the papers."
            : "The approval's own list.",
        }),
      ],
    });
  }
  const appraisal = flow.appraisal;
  if (appraisal !== null) {
    sections.push({
      title: "Appraisal",
      rows: [
        row("judged", "studies judged", appraisal.judged, { studies: true }),
        row("confirmed", "confirmed", appraisal.confirmed, { studies: true }),
        row("left-to-confirm", "left to confirm before approval", appraisal.left_to_confirm, { studies: true, note: "The approval's own list." }),
        row("not-judged", "not judged yet", appraisal.not_judged, { studies: true }),
      ],
    });
  }
  return sections;
}

const REPORT: Record<ReviewFlow["report"]["state"], string> = {
  not_started: "not started",
  drafting: "being drafted",
  awaiting_review: "waiting for your check",
  failed: "failed",
  signed_off: "signed off",
};

interface Props {
  slug: string;
  flow: ReviewFlow;
  onClose: () => void;
}

/** The panel: the counts by stage, and the papers of the one chosen below them. */
export default function FlowPanel({ slug, flow, onClose }: Props) {
  const sections = flowSections(flow);
  // only the key is kept: the row, its count and its ids are read from the latest /flow on every
  // render, so the list never disagrees with its count; a row gone, hidden or at 0 shows no list (#1028 R1-1)
  const [chosenKey, setChosenKey] = useState<string | null>(null);
  const chosen = sections.flatMap((s) => s.rows).find((r) => r.key === chosenKey && r.count !== "hidden" && r.count > 0) ?? null;
  // titles: the library's papers, and for a study its primary report (loaded once a study count is chosen)
  const papers = useLoad(`flow-papers:${slug}`, () => api.papers(slug));
  const [wantStudies, setWantStudies] = useState(false);
  const studies = useLoad(wantStudies ? `flow-studies:${slug}` : null, () => api.appraisal(slug));
  const choose = (r: FlowRow) => {
    if (r.studies) setWantStudies(true);
    setChosenKey(chosenKey === r.key ? null : r.key);
  };
  const titleOf = (id: string, study: boolean) => {
    const paperId = study ? (studies.data?.studies.find((s) => s.study_id === id)?.primary_report ?? id) : id;
    const paper = Array.isArray(papers.data?.papers) ? papers.data.papers.find((p) => p.id === paperId) : undefined;
    return { title: paper?.title || paperId, year: paper?.year ?? null };
  };
  return (
    <Dialog title="Paper flow" wide onClose={onClose}>
      <div className="flow-panel">
        {/* a phone has no Escape key: the panel fills its screen and closes here */}
        <button type="button" className="secondary small flow-close" onClick={onClose}>
          Close
        </button>
        <p className="hint">Choose a count to see its papers. Every count is the one its stage's page and approval use.</p>
        {sections.map((section) => (
          <section key={section.title} className="flow-section" aria-label={section.title}>
            <h3>{section.title}</h3>
            <ul className="flow-rows">
              {section.rows.map((r) => (
                <li key={r.key} className={chosen?.key === r.key ? "chosen" : undefined}>
                  <span className="flow-count">
                    {r.count === "hidden" ? <span className="quiet">hidden</span> : <b>{r.count}</b>} {r.label}
                  </span>
                  {r.count !== "hidden" && r.count > 0 && (
                    <button
                      type="button"
                      className="link"
                      aria-pressed={chosen?.key === r.key}
                      aria-label={`See the ${r.count} ${r.studies ? (r.count === 1 ? "study" : "studies") : r.count === 1 ? "paper" : "papers"}: ${r.label}`}
                      onClick={() => choose(r)}
                    >
                      See
                    </button>
                  )}
                  {r.note && <span className="flow-note">{r.note}</span>}
                </li>
              ))}
            </ul>
          </section>
        ))}
        <p className="flow-report">
          The report: {flow.report.version === null ? "" : `version ${flow.report.version}, `}
          {REPORT[flow.report.state]}.
        </p>
        {chosen && (
          <ChosenList
            row={chosen}
            titleOf={titleOf}
            // a failed load is said, never shown as ids in place of titles (#1028 R1-2)
            error={papers.error ?? (chosen.studies ? studies.error : null)}
            reading={papers.data === null || (chosen.studies === true && studies.data === null)}
          />
        )}
      </div>
    </Dialog>
  );
}

/** The papers (or studies) of the chosen count, drawn only near the view when the list is long. */
function ChosenList({
  row: chosen,
  titleOf,
  error,
  reading,
}: {
  row: FlowRow;
  titleOf: (id: string, study: boolean) => { title: string; year: number | null };
  error: string | null;
  /** The titles are still being read: the ids are not shown in their place meanwhile. */
  reading: boolean;
}) {
  const { ref, pieces } = useVisibleRows(chosen.ids.length, { rowHeight: 30 });
  // the list opens under the counts: bring it into view when another count is chosen, and again
  // once its titles are drawn, since the section is short while they are read (#1028 R2-1)
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    section.current?.scrollIntoView?.({ block: "nearest" });
  }, [chosen.key, reading]);
  const unit = chosen.studies ? (chosen.ids.length === 1 ? "study" : "studies") : chosen.ids.length === 1 ? "paper" : "papers";
  return (
    <section ref={section} className="flow-chosen" aria-label={`The ${unit}: ${chosen.label}`}>
      <h3>
        {chosen.label.charAt(0).toUpperCase() + chosen.label.slice(1)}: {chosen.ids.length} {unit}
      </h3>
      {error ? (
        <p className="error">The titles could not be read: {error}</p>
      ) : (
        reading && <p className="quiet">Reading the titles…</p>
      )}
      <ul ref={ref as RefObject<HTMLUListElement>}>
        {(error !== null || reading ? [] : pieces).map((piece) => {
          if (!("row" in piece)) return <li key={piece.key} data-spacer="true" aria-hidden="true" style={{ height: piece.room }} />;
          const id = chosen.ids[piece.row];
          const { title, year } = titleOf(id, chosen.studies ?? false);
          return (
            <li key={id}>
              {title}
              {year !== null && <span className="quiet"> {year}</span>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
