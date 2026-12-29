// The Appraisal stage (H8-5, SPEC §3.9): the study × criterion grid of the project's appraisal
// tool. Each cell is the judgement that stands (the agent's draft or a person's), its quote check
// and who made it; each row carries the study's design and the agent's reason for it. A cell opens
// the judgement beside the paper at its quote (PaperSource, as on the Review page), where the
// person confirms it or gives their own with a reason. Studies with a failed quote check, then
// with an unquoted ("not reported") judgement, come first; within a study the API's order holds.
// Approve and Send back stay in the decision dock; the server's approval check has the last word.
// An item the agent could not judge (H8-10) is a "Needs you" cell that opens straight on the
// person's own judgement; a study's design can be corrected, with a reason, from its row.
import "./AppraisalPage.css";
import { useCanAct, useRunWait, cannot } from "../../access";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useVisibleRows } from "../../components/visibleRows";
import {
  api,
  type AppraisalCriterion,
  type AppraisalGap,
  type AppraisalRecord,
  type AppraisalStudy,
  type AppraisalTool,
  type Paper,
  type ProjectStatus,
} from "../../api";
import { NEEDS_CHECK, TabEdge, useFocusBackAcross, useTabInside } from "../../components/focus";
import PaperSource from "../../PaperSource";
import { Working } from "../../PaperUpload";
import LoadingWork from "../../components/LoadingWork";
import { CHECK_HELP, CHECK_WORDS, type AnswerFact } from "../../reviewView";
import { CostEstimate } from "../../CostEstimate";
import { useLoad } from "../../data/useLoad";
import { useJob } from "../../useJob";
import { Blockers, MoreCounts, Steps, count, typing } from "../../Workbench";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped by the stage view whenever something changed on the server. */
  revision: number;
  onChanged: () => void;
}

const AGENT = "appraisal-agent";

/** A judgement is final once a person confirmed or made it. */
const isOpen = (r: AppraisalRecord) => r.by === AGENT;
const failed = (r: AppraisalRecord) => r.quote_check === "not_found" || r.quote_check === "wrong_page";
/** An item the agent left for the person stands in the grid as a record with no judgement. */
const GAP = "gap:";
const isGap = (r: AppraisalRecord) => r.id.startsWith(GAP);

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
const withGaps = (study: AppraisalStudy): AppraisalStudy => ({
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

/** Every item of the tool in its own order: screening questions, criteria, then each category's. */
function toolItems(tool: AppraisalTool): AppraisalCriterion[] {
  return [...(tool.screening?.items ?? []), ...tool.criteria, ...tool.categories.flatMap((c) => c.criteria)];
}

interface Ref {
  study: string;
  item: string;
}

export default function AppraisalPage({ slug, person, status, revision, onChanged }: Props) {
  // what an action or a finished run said went wrong; a failed load is `loaded.error`
  const [refusal, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [open, setOpen] = useState<Ref | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [designing, setDesigning] = useState<{ study: string; design: string; reason: string } | null>(null);

  const current = status.checkpoint === "appraisal";
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const editable = current && jobId === null;

  // the judgements and the library, read together (H14-2a's loader): a reload keeps what is on
  // screen until the new answer arrives, and a failed one keeps it and says why
  const loaded = useLoad(
    `appraisal:${slug}`,
    async () => {
      const [view, library] = await Promise.all([api.appraisal(slug), api.papers(slug)]);
      return { view, papers: new Map(library.papers.map((p) => [p.id, p])) };
    },
    { revision },
  );
  const view = loaded.data?.view ?? null;
  const papers = useMemo(() => loaded.data?.papers ?? new Map<string, Paper>(), [loaded.data]);
  const error = refusal ?? loaded.error;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  useEffect(() => {
    if (notice === null) return;
    const timer = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(timer);
  }, [notice]);

  const rows = useMemo(
    () => (view ? view.studies.map(withGaps).map((s, i) => ({ s, i })).sort((a, b) => urgency(a.s) - urgency(b.s) || a.i - b.i).map((x) => x.s) : []),
    [view],
  );
  // a grid of thousands of studies draws only the rows near its view (H14-3b). The study whose cell
  // opened the panel stays drawn while it is open and after: the panel gives focus back to that
  // cell when it closes (#762), even after stepping or confirming on to other studies
  const [kept, setKept] = useState<string | null>(null);
  const [wasOpen, setWasOpen] = useState(false);
  if ((open !== null) !== wasOpen) {
    setWasOpen(open !== null);
    if (open !== null) setKept(open.study);
  }
  // a study's open "Correct design" form keeps its row too, so scrolling away never unmounts it
  const keepStudy = designing?.study ?? kept;
  const { ref: rowsRef, pieces } = useVisibleRows(rows.length, { rowHeight: 120, keep: rows.findIndex((r) => r.study_id === keepStudy) });
  // the order j and k walk: row by row, each study's judgements as the API orders them
  const queue = useMemo(() => rows.flatMap((s) => s.judgements.map((r) => ({ study: s.study_id, item: r.item_id, open: isOpen(r) }))), [rows]);
  const openStudy = open ? rows.find((s) => s.study_id === open.study) ?? null : null;
  const openRecord = openStudy?.judgements.find((r) => r.item_id === open?.item) ?? null;
  const title = (study: AppraisalStudy) => papers.get(study.primary_report)?.title ?? study.primary_report;

  /** The next (or previous) judgement after ``from`` that a person has not confirmed. */
  function neighbour(from: Ref | null, direction: 1 | -1): Ref | null {
    const at = from ? queue.findIndex((q) => q.study === from.study && q.item === from.item) : -1;
    // both directions wrap around the grid
    const forward = [...queue.slice(at + 1), ...queue.slice(0, at + 1)];
    const ordered = direction === 1 ? forward : [...forward].reverse();
    const next = ordered.find((q) => q.open && !(from && q.study === from.study && q.item === from.item));
    return next ? { study: next.study, item: next.item } : null;
  }

  /** Records a person's judgement; the API's refusal comes back to show beside it. */
  async function record(work: () => Promise<unknown>, message: string, moveOn: boolean): Promise<string | null> {
    const done = open;
    setBusy(true);
    try {
      await work();
      setNotice(message);
      setError(null);
      if (moveOn && done) setOpen(neighbour(done, 1) ?? done);
      onChanged(); // the stage view's revision reloads this page
      return null;
    } catch (err) {
      return (err as Error).message;
    } finally {
      setBusy(false);
    }
  }

  async function confirmStudy(study: AppraisalStudy) {
    setBusy(true);
    setError(null);
    try {
      const done = await api.confirmStudy(slug, person.trim(), study.study_id);
      const left = done.skipped.length;
      setNotice(
        `Confirmed ${count(done.recorded.length, "judgement")} of ${title(study)}.` +
          (left > 0 ? ` Open ${left === 1 ? "the other" : `the other ${left}`} yourself: the quote was not found (${done.skipped.join(", ")}).` : ""),
      );
      onChanged(); // the stage view's revision reloads this page
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveDesign() {
    if (designing === null) return;
    setBusy(true);
    setError(null);
    try {
      await api.correctDesign(slug, person.trim(), designing.study, designing.design.trim(), designing.reason.trim());
      setDesigning(null);
      setNotice("The design is corrected.");
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // keyboard while the panel is open: j/k next / previous judgement that needs you, Esc close (the
  // panel itself handles c, so a refusal shows beside the judgement and an open override blocks it)
  const keys = useRef<{ step: (direction: 1 | -1) => void }>({ step: () => {} });
  useEffect(() => {
    keys.current = {
      step: (direction) => {
        const next = neighbour(open, direction);
        if (next) setOpen(next);
      },
    };
  });
  useEffect(() => {
    if (open === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && typing(event)) {
        (event.target as HTMLElement).blur(); // leave the field; a second Esc closes the panel
        return;
      }
      if (event.key === "Escape") return setOpen(null);
      if (typing(event)) return;
      const key = event.key.toLowerCase();
      if (key === "j") keys.current.step(1);
      else if (key === "k") keys.current.step(-1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  if (view === null) {
    return error ? (
      <p className="error" role="alert">
        {error}
      </p>
    ) : (
      <LoadingWork text="Loading the appraisal…" />
    );
  }

  const all = rows.flatMap((s) => s.judgements);
  const openCount = all.filter(isOpen).length;
  const appraised = rows.filter((s) => s.judgements.length > 0).length;
  const labels = new Map(view.tool.answers.map((a) => [a.id, a.label]));
  const used = new Set(all.map((r) => r.item_id));
  const columns = toolItems(view.tool).filter((c) => used.has(c.id));

  return (
    <div className="screen-page appraisal-page">
      <section className="screen-progress" aria-label="Appraisal progress">
        <Steps
          steps={[
            {
              title: "Agent appraises",
              body: `${appraised} of ${count(view.studies.length, "included study", "included studies")} appraised`,
              done: view.studies.length > 0 && appraised === view.studies.length,
            },
            {
              title: "You confirm",
              body: `${all.length - openCount} of ${count(all.length, "judgement")} confirmed or overridden`,
              done: all.length > 0 && openCount === 0,
            },
          ]}
        />
        <MoreCounts label="Judgements and the tool">
        <div className="screen-totals" aria-label="Judgements">
          <span className="tally exclude">{all.filter((r) => isOpen(r) && failed(r)).length} failed quote checks</span>
          <span className="tally exclude">{all.filter(isGap).length} the agent could not judge</span>
          <span className="tally unsure">{all.filter((r) => isOpen(r) && !isGap(r) && r.quote === null).length} not reported</span>
          <span className="tally include">{all.length - openCount} confirmed</span>
        </div>
        <p className="hint">
          Tool: {view.tool.name}. Each criterion is reported on its own; no overall score is computed.
        </p>
        </MoreCounts>
      </section>
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {current &&
        (jobId !== null ? (
          <Working text="The agent is appraising each study, criterion by criterion, with quotes…" />
        ) : status.status === "awaiting_review" ? (
          <Blockers
            blockers={[
              appraised < view.studies.length && `${count(view.studies.length - appraised, "study", "studies")} not appraised`,
              openCount > 0 && `${count(openCount, "judgement")} not confirmed or overridden by you`,
            ].filter((b): b is string => typeof b === "string")}
            ready="Every judgement of every included study is confirmed or overridden."
          />
        ) : status.status !== "approved" ? (
          <section className="screen-controls" aria-label="Appraising">
            <p>
              {appraised > 0 && appraised < view.studies.length
                ? `The agent appraised ${appraised} of ${count(view.studies.length, "study", "studies")} before it stopped. Resume to appraise the rest.`
                : "The agent sets each included study's design, with a reason, then judges every criterion of the tool. A judgement that rests on the paper carries a quote, which is checked."}
            </p>
            <div className="actions">
              <button
                type="button"
                disabled={!named || busy || runWait !== null}
                title={runWait ?? undefined}
                onClick={() => {
                  setError(null);
                  api
                    .runAppraisal(slug)
                    .then((job) => setJobId(job.job_id))
                    .catch((err: Error) => setError(err.message));
                }}
              >
                {appraised > 0 && appraised < view.studies.length ? "Resume the appraisal agent" : "Run the appraisal agent"}
              </button>
            </div>
            {!named && <p className="hint">{cannot("run the agent")}</p>}
          </section>
        ) : null)}
      {current && status.status !== "approved" && status.status !== "awaiting_review" && (
        <CostEstimate slug={slug} run="appraisal" running={jobId !== null || status.status === "drafting"} />
      )}
      {rows.length === 0 ? (
        <p className="quiet">No study is included, so there is nothing to appraise.</p>
      ) : (
        <section className="grid-card" aria-label="Judgements by study">
          <div className="grid-scroll">
            <table className="answer-grid" aria-rowcount={rows.length + 1}>
              <thead>
                <tr aria-rowindex={1}>
                  <th scope="col" className="paper-col">
                    Study
                  </th>
                  {columns.map((c) => (
                    <th key={c.id} scope="col" title={c.text}>
                      <span className="crit-id">{c.id}</span>
                      <span className="q-text">{c.text}</span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody ref={rowsRef as RefObject<HTMLTableSectionElement>}>
                {pieces.map((piece) => {
                  if (!("row" in piece)) {
                    return (
                      <tr key={piece.key} data-spacer="true" aria-hidden="true">
                        <td colSpan={columns.length + 1} style={{ height: piece.room, padding: 0, border: 0 }} />
                      </tr>
                    );
                  }
                  const study = rows[piece.row];
                  const left = study.judgements.filter((r) => isOpen(r) && !isGap(r)).length;
                  const editingDesign = designing?.study === study.study_id ? designing : null;
                  const byItem = new Map(study.judgements.map((r) => [r.item_id, r]));
                  return (
                    <tr key={study.study_id} aria-rowindex={piece.row + 2}>
                      <th scope="row" className="paper-col">
                        <span className="queue-title">{title(study)}</span>
                        <span className="queue-meta">
                          {study.design ? <span className="chip">{study.design}</span> : <span className="hint">No design yet</span>}
                          {study.report_ids.length > 1 && <span className="hint">{count(study.report_ids.length, "report")}</span>}
                        </span>
                        {study.design_reason && <span className="hint design-reason">{study.design_reason}</span>}
                        {editable && editingDesign === null && (
                          <button
                            type="button"
                            className="secondary small"
                            disabled={!named || busy}
                            onClick={() => setDesigning({ study: study.study_id, design: study.design ?? "", reason: "" })}
                          >
                            Correct design
                          </button>
                        )}
                        {editingDesign && (
                          <form
                            className="correction"
                            aria-label={`Design of ${title(study)}`}
                            onSubmit={(event) => {
                              event.preventDefault();
                              void saveDesign();
                            }}
                          >
                            <label>
                              Design
                              <input value={editingDesign.design} onChange={(e) => setDesigning({ ...editingDesign, design: e.target.value })} />
                            </label>
                            <label>
                              Why (required)
                              <textarea rows={2} value={editingDesign.reason} onChange={(e) => setDesigning({ ...editingDesign, reason: e.target.value })} />
                            </label>
                            <div className="actions">
                              <button
                                type="submit"
                                className="small"
                                disabled={!named || busy || editingDesign.design.trim() === "" || editingDesign.reason.trim() === ""}
                              >
                                Save design
                              </button>
                              <button type="button" className="secondary small" onClick={() => setDesigning(null)}>
                                Cancel
                              </button>
                            </div>
                          </form>
                        )}
                        {editable && left > 0 && (
                          <button
                            type="button"
                            className="secondary small"
                            disabled={!named || busy}
                            onClick={() => void confirmStudy(study)}
                          >
                            Confirm all for this study
                          </button>
                        )}
                      </th>
                      {columns.map((c) => {
                        const r = byItem.get(c.id);
                        if (!r) {
                          return (
                            <td key={c.id}>
                              <span className="quiet cell-empty" title="Not a criterion for this study">
                                —
                              </span>
                            </td>
                          );
                        }
                        return (
                          <td key={c.id} className={isOpen(r) ? "needs" : undefined}>
                            <button
                              type="button"
                              className="cell"
                              aria-label={`${c.id} for ${title(study)}${isOpen(r) ? NEEDS_CHECK : ""}`}
                              onClick={() => setOpen({ study: study.study_id, item: c.id })}
                            >
                              <span className="cell-answer">{isGap(r) ? "Needs you" : labels.get(r.judgement) ?? r.judgement}</span>
                              <span className="cell-meta">
                                {isGap(r) ? (
                                  <span className="qc not_found">Agent could not judge</span>
                                ) : r.quote_check ? (
                                  <span className={`qc ${r.quote_check}`}>{CHECK_WORDS[r.quote_check]}</span>
                                ) : r.quote === null ? (
                                  <span className="qc">Not reported</span>
                                ) : null}
                                {isGap(r) ? null : isOpen(r) ? <span className="hint">agent</span> : <span className="checked">✓ {r.by}</span>}
                              </span>
                            </button>
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {editable && !named && <p className="hint">{cannot("confirm judgements")}</p>}
          <p className="hint keys">
            Open a cell to see its quote in the paper. In the panel: <kbd>j</kbd> <kbd>k</kbd> next / previous judgement that
            needs you · <kbd>c</kbd> confirm · <kbd>Esc</kbd> close
          </p>
        </section>
      )}
      {open && openStudy && openRecord && (
        <JudgementPanel
          key={`${open.study} ${open.item} ${openRecord.id}`}
          slug={slug}
          tool={view.tool}
          study={openStudy}
          record={openRecord}
          criterion={toolItems(view.tool).find((c) => c.id === openRecord.item_id) ?? { id: openRecord.item_id, text: "" }}
          papers={papers}
          title={title(openStudy)}
          editable={editable}
          named={named}
          busy={busy}
          onClose={() => setOpen(null)}
          onStep={(direction) => {
            const next = neighbour(open, direction);
            if (next) setOpen(next);
          }}
          onConfirm={() => record(() => api.confirmJudgement(slug, person.trim(), open.study, open.item), "Confirmed.", true)}
          onOverride={(input) =>
            record(
              () => api.overrideJudgement(slug, person.trim(), { study: open.study, item: open.item, ...input }),
              "Your judgement is recorded.",
              true,
            )
          }
        />
      )}
    </div>
  );
}

export interface OverrideInput {
  judgement: string;
  reason: string;
  quote: string | null;
  paper: string | null;
  page: number | null;
}

/** One judgement beside the paper: confirm it, or give your own with a reason. */
function JudgementPanel({
  slug,
  tool,
  study,
  record,
  criterion,
  papers,
  title,
  editable,
  named,
  busy,
  onClose,
  onStep,
  onConfirm,
  onOverride,
}: {
  slug: string;
  tool: AppraisalTool;
  study: AppraisalStudy;
  record: AppraisalRecord;
  criterion: AppraisalCriterion;
  papers: Map<string, Paper>;
  title: string;
  editable: boolean;
  named: boolean;
  busy: boolean;
  onClose: () => void;
  onStep: (direction: 1 | -1) => void;
  onConfirm: () => Promise<string | null>;
  onOverride: (input: OverrideInput) => Promise<string | null>;
}) {
  const [report, setReport] = useState(record.paper_id);
  const [shownPage, setShownPage] = useState(1);
  const gap = isGap(record);
  // an item the agent could not judge opens on the person's own judgement
  const [editing, setEditing] = useState<{ judgement: string; reason: string; quote: string; page: number | null } | null>(
    gap && editable ? { judgement: "", reason: "", quote: "", page: 1 } : null,
  );
  const [refused, setRefused] = useState<string | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  // Tab stays inside while it is open, and closing gives focus back to what opened it (#762)
  useTabInside(panel, close);
  useFocusBackAcross("appraisal", `${criterion.id} for ${title}`);
  const canConfirm = editable && named && !busy && editing === null && isOpen(record) && !gap;
  const confirmKey = useRef(() => {});
  useEffect(() => {
    confirmKey.current = () => {
      if (canConfirm) void onConfirm().then(setRefused);
    };
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() === "c" && !typing(event)) confirmKey.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const pressedOutside = useRef(false); // a selection dragged out of the panel must not close it

  useEffect(() => {
    close.current?.focus();
  }, []);

  const paper = papers.get(report) ?? { id: report, title: report };
  const label = tool.answers.find((a) => a.id === record.judgement)?.label ?? record.judgement;
  // the quote is looked for only in the report it cites
  const fact: AnswerFact | null =
    report === record.paper_id && !gap
      ? {
          paper_id: record.paper_id,
          question_id: record.item_id,
          answer: label,
          found: record.quote !== null,
          quote: record.quote,
          page: record.page,
          quote_check: record.quote_check,
          by: record.by,
          verified_by: null,
          source: isOpen(record) ? "agent" : "person",
        }
      : null;
  // what a person had decided before the send-back, shown only beside the agent's new draft (#395)
  const earlier = isOpen(record) ? (record.earlier ?? null) : null;
  const earlierLabel = earlier ? (tool.answers.find((a) => a.id === earlier.judgement)?.label ?? earlier.judgement) : "";
  const earlierReport = earlier?.paper_id ?? null;
  const typed = editing !== null && (editing.judgement !== "" || editing.reason.trim() !== "");
  const sameAnswer = earlier !== null && !gap && earlier.judgement === record.judgement;
  const needsQuote = editing ? tool.answers.find((a) => a.id === editing.judgement)?.needs_quote ?? false : false;
  const ready =
    editing !== null &&
    editing.judgement !== "" &&
    editing.reason.trim() !== "" &&
    (!needsQuote || (editing.quote.trim() !== "" && (editing.page ?? 0) >= 1));

  async function save() {
    if (editing === null || !ready) return;
    const input: OverrideInput = {
      judgement: editing.judgement,
      reason: editing.reason.trim(),
      quote: needsQuote ? editing.quote.trim() : null,
      paper: needsQuote ? report : null,
      page: needsQuote ? editing.page : null,
    };
    setRefused(await onOverride(input));
  }

  return (
    <div
      className="viewer-backdrop"
      onMouseDown={(event) => {
        pressedOutside.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (pressedOutside.current && event.target === event.currentTarget) onClose();
      }}
    >
      <aside
        ref={panel}
        className="viewer evidence"
        role="dialog"
        aria-modal="true"
        aria-label={`${criterion.id} for ${title}`}
        data-focus-chain="appraisal"
        onClick={(event) => event.stopPropagation()}
      >
        <TabEdge box={panel} />
        <header className="viewer-head">
          <div>
            <p className="eyebrow">
              {criterion.id} · {title}
            </p>
            <h2>{criterion.text}</h2>
          </div>
          <div className="evidence-nav">
            <button type="button" className="secondary small" onClick={() => onStep(-1)} title="Previous judgement that needs you (k)">
              ← Previous
            </button>
            <button type="button" className="secondary small" onClick={() => onStep(1)} title="Next judgement that needs you (j)">
              Next →
            </button>
            <button ref={close} type="button" className="secondary small" onClick={onClose}>
              Close
            </button>
          </div>
        </header>
        <div className="evidence-body">
          <section className="evidence-answer" aria-label="The judgement">
            {gap ? (
              <>
                <p className="screen-flags">
                  <span className="chip warn">The agent could not judge this</span>
                </p>
                <p>
                  Why: {record.reason}. Give your own judgement with a reason, and a quote and page when the answer needs
                  one.
                </p>
              </>
            ) : (
              <>
                {isOpen(record) && (
                  <p className="screen-flags">
                    <span className="chip warn">Needs your check</span>
                  </p>
                )}
                <p className="answer-text">{label}</p>
                <p>{record.reason}</p>
              </>
            )}
            {gap ? null : record.quote !== null ? (
              <blockquote className="quote">
                “{record.quote}”<span className="hint"> p. {record.page}</span>
              </blockquote>
            ) : (
              <p className="hint">
                No quote: the agent found this not reported in the paper. Confirm it if the paper indeed says nothing on it,
                or give your own judgement.
              </p>
            )}
            {!gap && record.quote_check && (
              <p className={`check-line ${record.quote_check}`}>
                <span className={`qc ${record.quote_check}`}>{CHECK_WORDS[record.quote_check]}</span> {CHECK_HELP[record.quote_check]}
              </p>
            )}
            <p className="hint" hidden={gap}>
              {isOpen(record) ? "The agent's judgement. Not checked by a person yet." : `${record.confirms ? "Confirmed" : "Judged"} by ${record.by}.`}
            </p>
            {earlier && (
              <section className="earlier-judgement" aria-label="The judgement before this draft">
                <h3>Before this draft: {earlierLabel}</h3>
                <p className="hint">
                  {earlier.confirmed ? `${earlier.by} confirmed the agent's draft of the time` : `${earlier.by}'s own judgement`},{" "}
                  <time dateTime={earlier.at}>{new Date(earlier.at).toLocaleDateString()}</time>. The agent has judged this
                  study again since, so it no longer counts.{" "}
                  {gap ? "" : sameAnswer ? "The new draft gives the same answer." : "The new draft gives a different answer."}
                </p>
                <p>{earlier.reason}</p>
                {earlier.quote !== null && (
                  <blockquote className="quote">
                    “{earlier.quote}”
                    <span className="hint">
                      {" "}
                      p. {earlier.page}
                      {earlierReport !== null && earlierReport !== record.paper_id ? `, ${papers.get(earlierReport)?.title ?? earlierReport}` : ""}
                    </span>
                  </blockquote>
                )}
                {earlier.quote !== null && earlier.quote_check && (
                  <p className={`check-line ${earlier.quote_check}`}>
                    <span className={`qc ${earlier.quote_check}`}>{CHECK_WORDS[earlier.quote_check]}</span> when it was checked
                    against that report.
                  </p>
                )}
                {editable && (
                  <button
                    type="button"
                    className="secondary small"
                    // it would replace what the person has typed in their own form
                    disabled={!named || busy || typed}
                    title={typed ? "Clear what you have typed in your judgement first." : undefined}
                    onClick={() => {
                      setRefused(null);
                      // the quote belongs to the report it was taken from, which the save cites
                      if (earlier.quote !== null && earlierReport !== null) setReport(earlierReport);
                      setEditing({ judgement: earlier.judgement, reason: earlier.reason, quote: earlier.quote ?? "", page: earlier.page ?? shownPage });
                    }}
                  >
                    Start from it
                  </button>
                )}
              </section>
            )}
            {study.design && (
              <p className="hint">
                Design: <strong>{study.design}</strong>. {study.design_reason}
              </p>
            )}
            {refused && (
              <p className="error" role="alert">
                {refused}
              </p>
            )}
            {editable && editing === null && (
              <div className="actions">
                {isOpen(record) && !gap && (
                  <button
                    type="button"
                    className="approve"
                    disabled={!named || busy}
                    onClick={() => void onConfirm().then(setRefused)}
                  >
                    Confirm <kbd aria-hidden="true">c</kbd>
                  </button>
                )}
                <button
                  type="button"
                  className="secondary"
                  disabled={!named || busy}
                  onClick={() => {
                    setRefused(null);
                    // the draft's quote is from the draft's report, even after Start from it chose another
                    setReport(record.paper_id);
                    setEditing({ judgement: "", reason: "", quote: record.quote ?? "", page: record.page ?? shownPage });
                  }}
                >
                  {gap ? "Give your judgement" : "Override"}
                </button>
              </div>
            )}
            {editing !== null && (
              <form
                className="correction"
                aria-label="Your judgement"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (named && !busy) void save();
                }}
              >
                <label>
                  Judgement
                  <select aria-label="Judgement" value={editing.judgement} onChange={(e) => setEditing({ ...editing, judgement: e.target.value })}>
                    <option value="">Choose…</option>
                    {tool.answers.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Reason (required)
                  <textarea aria-label="Reason (required)" rows={3} value={editing.reason} onChange={(e) => setEditing({ ...editing, reason: e.target.value })} />
                </label>
                {needsQuote && (
                  <>
                    {study.report_ids.length > 1 && (
                      <label>
                        Report
                        <select aria-label="Report" value={report} onChange={(e) => setReport(e.target.value)}>
                          {study.report_ids.map((id) => (
                            <option key={id} value={id}>
                              {papers.get(id)?.title ?? id}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    <label>
                      Quote
                      <textarea aria-label="Quote" rows={3} value={editing.quote} onChange={(e) => setEditing({ ...editing, quote: e.target.value })} />
                    </label>
                    <label className="page-field">
                      Page
                      <input
                        aria-label="Page"
                        type="number"
                        min={1}
                        value={editing.page ?? ""}
                        onChange={(e) => setEditing({ ...editing, page: e.target.value === "" ? null : Number(e.target.value) })}
                      />
                    </label>
                  </>
                )}
                <p className="hint">
                  {needsQuote
                    ? "This answer rests on what the paper says: give the quote and its page. It is checked against the report shown."
                    : "Say why. Your judgement is recorded with your name."}
                </p>
                <div className="actions">
                  <button type="submit" disabled={!ready || !named || busy}>
                    Save my judgement
                  </button>
                  <button type="button" className="secondary" onClick={() => setEditing(null)}>
                    Cancel
                  </button>
                </div>
              </form>
            )}
            {!named && editable && <p className="hint">{cannot("confirm judgements")}</p>}
          </section>
          <PaperSource
            slug={slug}
            paper={paper}
            answer={fact}
            choice={`${record.id} ${report}`}
            canTake={editable && editing !== null && needsQuote}
            named={named}
            onShown={setShownPage}
            onTake={(text, page) => setEditing((now) => (now ? { ...now, quote: text, page } : now))}
          />
        </div>
        <TabEdge box={panel} end />
      </aside>
    </div>
  );
}
