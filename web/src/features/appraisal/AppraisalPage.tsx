// The Appraisal stage (H8-5, SPEC §3.9): the study × criterion grid of the project's appraisal
// tool. Each cell is the judgement that stands (the agent's draft or a person's), its quote check
// and who made it, in a small cell so the whole tool fits; a study's design and the agent's reason
// for it are one step away. Where the page has room the judgement in hand stands beside the grid
// (#1019; AppraisalPage.css says when); "Show it in the paper", or a cell where there is no room, opens it
// beside the paper at its quote (PaperSource, as on the Review page), where the person confirms it
// or gives their own with a reason. Studies with a failed quote check, then
// with an unquoted ("not reported") judgement, come first; within a study the API's order holds.
// "Study by study" (StudyReview.tsx, #1026) shows one study's judgements beside its paper instead;
// this page keeps the order, the judgement in hand and the keyboard for both.
// Approve and Send back stay in the decision dock; the server's approval check has the last word.
// An item the agent could not judge (H8-10) is a "Needs you" cell that opens straight on the
// person's own judgement; a study's design can be corrected, with a reason, from its row.
import "./AppraisalPage.css";
import { useCanAct, useRunWait, cannot } from "../../access";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useSteadyOrder } from "../../components/steadyOrder";
import { useVisibleRows } from "../../components/visibleRows";
import {
  api,
  type AppraisalCriterion,
  type AppraisalRecord,
  type AppraisalStudy,
  type AppraisalTool,
  type Paper,
  type ProjectStatus,
} from "../../api";
import { NEEDS_CHECK, TabEdge, useFocusBackAcross, useTabInside } from "../../components/focus";
import PaperSource from "../../PaperSource";
import { CellFace, JudgementFacts, OverrideForm, StartFrom } from "./Judgement";
import StudyReview from "./StudyReview";
import {
  cellSays,
  criterionOf,
  draftOf,
  failed,
  inToolOrder,
  isGap,
  isOpen,
  isTyped,
  needsQuote,
  quoteFact,
  soonest,
  studyState,
  toolItems,
  withGaps,
  type OverrideDraft,
  type OverrideInput,
  type Ref,
} from "./appraisalView";
import { Working } from "../../PaperUpload";
import LoadingWork from "../../components/LoadingWork";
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


const studyId = (s: AppraisalStudy) => s.study_id;
const needsPerson = (s: AppraisalStudy) => s.judgements.some(isOpen);

/** Whether the CSS shows ``box``: not `display: none`, itself or around it. */
const onScreen = (box: HTMLElement | null) => (box?.getClientRects().length ?? 0) > 0;

/** Study by study, or the table; the choice is kept in this browser. */
type Layout = "studies" | "table";
const LAYOUT_KEY = "literate.appraisal.layout";

function savedLayout(): Layout {
  try {
    return localStorage.getItem(LAYOUT_KEY) === "studies" ? "studies" : "table";
  } catch {
    return "table";
  }
}

export default function AppraisalPage({ slug, person, status, revision, onChanged }: Props) {
  // what an action or a finished run said went wrong; a failed load is `loaded.error`
  const [refusal, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // the judgement open beside its paper, over the page; `edit` opens it on the person's own judgement
  const [open, setOpen] = useState<(Ref & { edit?: boolean }) | null>(null);
  const [chosen, setChosen] = useState<Ref | null>(null); // the one in hand on the page
  const [layout, setLayout] = useState<Layout>(savedLayout);
  const [editingStudy, setEditingStudy] = useState(false); // an open form holds its study in place
  const [asked, setAsked] = useState(0); // clicks on "Go to the next", study by study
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

  const studies = useMemo(() => view?.studies.map(withGaps) ?? [], [view]);
  const rows = useSteadyOrder(studies, studyId, needsPerson, soonest);
  // a grid of thousands of studies draws only the rows near its view (H14-3b). The study whose cell
  // opened the panel (or that was chosen last) stays drawn while it is open and after: the panel
  // gives focus back to that cell when it closes (#762), even after stepping or confirming on to
  // other studies
  const [kept, setKept] = useState<string | null>(null);
  const [wasOpen, setWasOpen] = useState(false);
  if ((open !== null) !== wasOpen) {
    setWasOpen(open !== null);
    if (open !== null) setKept(open.study);
  }
  // opening a study's "Correct design" form keeps its row too, until another judgement is chosen;
  // what is typed there is this page's state, so a row not drawn for a while loses none of it
  const { ref: rowsRef, pieces } = useVisibleRows(rows.length, { rowHeight: 56, keep: rows.findIndex((r) => r.study_id === kept) });
  // the order j and k walk: row by row, each study's judgements as the API orders them
  const queue = rows.flatMap((s) => (layout === "studies" && view ? inToolOrder(view.tool, s) : s.judgements).map((r) => ({ study: s.study_id, item: r.item_id, open: isOpen(r) })));
  const find = (ref: Ref | null) => {
    const study = ref ? rows.find((s) => s.study_id === ref.study) : undefined;
    const record = study?.judgements.find((r) => r.item_id === ref?.item);
    return study && record ? { study, record } : null;
  };
  const opened = find(open);
  // in hand: what was chosen, else the first that needed the person when the page opened. That one is
  // kept, not worked out again: a reload (a colleague confirmed it, "Confirm all") must not put
  // another judgement under the person's Confirm or their open form (#1026)
  const [first, setFirst] = useState<Ref | null>(null);
  const start = queue.find((q) => q.open) ?? queue[0];
  // Only while the agent's run writes judgements does it follow the list, until the judgements read
  // after the run are here (#1029): not past one the person chose, nor under an open form, and
  // nothing can be confirmed or written meanwhile.
  const drafting = jobId !== null || (current && status.status === "drafting");
  const [runSeen, setRunSeen] = useState(false);
  if (drafting !== runSeen && (drafting || !loaded.loading)) setRunSeen(drafting);
  const following = runSeen && chosen === null && open === null && !editingStudy;
  const moved = following && start !== undefined && !(first?.study === start.study && first.item === start.item);
  if (start && (moved || find(first) === null)) setFirst({ study: start.study, item: start.item });
  const canAct = editable && !following;
  const inHand = find(chosen) ?? find(first);
  const beside = inHand && { study: inHand.study.study_id, item: inHand.record.item_id };
  const title = useCallback((study: AppraisalStudy) => papers.get(study.primary_report)?.title ?? study.primary_report, [papers]);

  /** The next (or previous) judgement after ``from`` that a person has not confirmed. */
  function neighbour(from: Ref | null, direction: 1 | -1, among = queue): Ref | null {
    const at = from ? among.findIndex((q) => q.study === from.study && q.item === from.item) : -1;
    // both directions wrap around the grid
    const forward = [...among.slice(at + 1), ...among.slice(0, at + 1)];
    const ordered = direction === 1 ? forward : [...forward].reverse();
    const next = ordered.find((q) => q.open && !(from && q.study === from.study && q.item === from.item));
    return next ? { study: next.study, item: next.item } : null;
  }

  const side = useRef<HTMLElement>(null);
  /** Whether the judgement in hand is on screen: always study by study; beside the grid the page's
   * width decides (CSS). */
  const hasSide = () => layout === "studies" || onScreen(side.current);
  /** Show a judgement: beside the grid where there is room, else beside its paper. */
  function show(ref: Ref) {
    setChosen(ref);
    if (hasSide()) setKept(ref.study);
    else setOpen(ref);
  }
  /** Step on from the judgement on show to the next (or previous) that needs the person. */
  function step(direction: 1 | -1) {
    if (editingStudy) return; // the form open on the study in hand must be saved or cancelled first
    const next = neighbour(open ?? beside, direction);
    if (next === null) return;
    if (open === null) return show(next);
    setChosen(next);
    setOpen(next);
  }
  /** Go to the next: the one on show when it still needs the person and nothing was chosen yet. */
  function goToNext() {
    setAsked((n) => n + 1);
    if (chosen === null && !hasSide() && beside && inHand && isOpen(inHand.record)) show(beside);
    else step(1);
  }
  // the chosen cell is in the grid's view, also when a step chose one further down
  const grid = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (chosen !== null && onScreen(side.current)) grid.current?.querySelector('[aria-current="true"]')?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [chosen]);

  /** Records a person's judgement; the API's refusal comes back to show beside it. */
  async function record(work: () => Promise<unknown>, message: string, moveOn: boolean): Promise<string | null> {
    const done = open ?? beside;
    const inPanel = open !== null;
    setBusy(true);
    try {
      await work();
      setNotice(message);
      setError(null);
      if (moveOn && done) {
        // without `edit`: a saved judgement comes back to read, not as an empty form
        // study by study it stays with the study, as Review stays with the paper
        const among = layout === "studies" ? queue.filter((q) => q.study === done.study) : queue;
        const next = neighbour(done, 1, among) ?? { study: done.study, item: done.item };
        setChosen(next);
        if (inPanel) setOpen(next);
        else setKept(next.study);
      }
      onChanged(); // the stage view's revision reloads this page
      return null;
    } catch (err) {
      return (err as Error).message;
    } finally {
      setBusy(false);
    }
  }

  const override = (of: Ref, input: OverrideInput) =>
    record(() => api.overrideJudgement(slug, person.trim(), { study: of.study, item: of.item, ...input }), "Your judgement is recorded.", true);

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

  // the keyboard: j/k next / previous judgement that needs you, Esc closes the panel, c confirms
  // beside the grid (the panel itself handles c, so a refusal shows beside the judgement and an
  // open override blocks it)
  const [refusedBeside, setRefusedBeside] = useState<{ of: string; why: string } | null>(null);
  const canConfirmBeside = canAct && named && !busy && !editingStudy && inHand !== null && isOpen(inHand.record) && !isGap(inHand.record);
  async function confirmBeside(): Promise<string | null> {
    if (!canConfirmBeside || beside === null) return null;
    const why = await record(() => api.confirmJudgement(slug, person.trim(), beside.study, beside.item), "Confirmed.", true);
    setRefusedBeside(why === null ? null : { of: `${beside.study} ${beside.item}`, why });
    return why;
  }
  const keys = useRef<(key: string) => void>(() => {});
  useEffect(() => {
    keys.current = (key) => {
      // beside the grid only when it is on screen and nothing is open over the page
      if (open === null && (!hasSide() || document.querySelector('[aria-modal="true"]') !== null)) return;
      if (key === "j") step(1);
      else if (key === "k") step(-1);
      else if (key === "c" && open === null) void confirmBeside();
    };
  });
  const panelOpen = open !== null;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (!panelOpen) return;
        if (typing(event)) (event.target as HTMLElement).blur(); // leave the field; a second Esc closes the panel
        else setOpen(null);
        return;
      }
      if (typing(event)) return;
      keys.current(event.key.toLowerCase());
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [panelOpen]);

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
  function chooseLayout(next: Layout) {
    setLayout(next);
    try {
      localStorage.setItem(LAYOUT_KEY, next);
    } catch {
      // the choice just lasts until the page is closed
    }
  }
  const labels = new Map(view.tool.answers.map((a) => [a.id, a.label]));
  const used = new Set(all.map((r) => r.item_id));
  const columns = toolItems(view.tool).filter((c) => used.has(c.id));

  /** A study's design with its reason, and what can be done for the whole study: in the study's row
   * where the grid stands alone, else beside the grid. The CSS shows one of the two. */
  const studyMore = (study: AppraisalStudy) => {
    const left = study.judgements.filter((r) => isOpen(r) && !isGap(r)).length;
    const editingDesign = designing?.study === study.study_id ? designing : null;
    return (
      <>
        {study.design_reason && <span className="hint design-reason">{study.design_reason}</span>}
        {editable && editingDesign === null && (
          <button
            type="button"
            className="secondary small"
            disabled={!named || busy}
            onClick={() => {
              setKept(study.study_id);
              setDesigning({ study: study.study_id, design: study.design ?? "", reason: "" });
            }}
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
              <button type="submit" className="small" disabled={!named || busy || editingDesign.design.trim() === "" || editingDesign.reason.trim() === ""}>
                Save design
              </button>
              <button type="button" className="secondary small" onClick={() => setDesigning(null)}>
                Cancel
              </button>
            </div>
          </form>
        )}
        {canAct && left > 0 && (
          <button type="button" className="secondary small" disabled={!named || busy || editingStudy} onClick={() => void confirmStudy(study)}>
            Confirm all for this study
          </button>
        )}
      </>
    );
  };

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
            action={
              openCount > 0 && (
                <button type="button" className="link" disabled={busy || editingStudy} onClick={goToNext}>
                  Go to the next
                </button>
              )
            }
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
        <>
        <div className="review-layout" role="group" aria-label="View">
          <button type="button" className={`chip-button${layout === "studies" ? " chosen" : ""}`} aria-pressed={layout === "studies"} disabled={busy} onClick={() => chooseLayout("studies")}>
            Study by study
          </button>
          <button type="button" className={`chip-button${layout === "table" ? " chosen" : ""}`} aria-pressed={layout === "table"} disabled={editingStudy || busy} onClick={() => chooseLayout("table")}>
            Table
          </button>
        </div>
        {layout === "studies" && inHand && beside ? (
          <StudyReview
            slug={slug}
            tool={view.tool}
            rows={rows}
            papers={papers}
            title={title}
            study={inHand.study}
            item={beside.item}
            asked={asked}
            editable={canAct}
            named={named}
            busy={busy}
            canConfirm={canConfirmBeside}
            refused={refusedBeside?.of === `${beside.study} ${beside.item}` ? refusedBeside.why : null}
            more={studyMore(inHand.study)}
            onChoose={setChosen}
            onEditing={setEditingStudy}
            onConfirm={confirmBeside}
            onOverride={(item, input) => override({ study: beside.study, item }, input)}
          />
        ) : layout === "studies" ? (
          <p className="quiet">No study is appraised yet.</p>
        ) : (
        <div className="appraisal-columns">
        <section className="grid-card" aria-label="Judgements by study">
          <div className="grid-scroll" ref={grid}>
            <table className="answer-grid compact" aria-rowcount={rows.length + 1}>
              <thead>
                <tr aria-rowindex={1}>
                  <th scope="col" className="paper-col">
                    Study
                  </th>
                  {columns.map((c) => (
                    <th key={c.id} scope="col" title={c.text}>
                      <span className="crit-id">{c.id}</span>
                      <span className="visually-hidden">{c.text}</span>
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
                  const byItem = new Map(study.judgements.map((r) => [r.item_id, r]));
                  return (
                    <tr key={study.study_id} aria-rowindex={piece.row + 2}>
                      <th scope="row" className="paper-col">
                        <span className="queue-title">{title(study)}</span>
                        <span className="queue-meta">
                          {[study.design ?? "No design yet", study.report_ids.length > 1 && count(study.report_ids.length, "report"), studyState(study)]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                        <div className="study-more">{studyMore(study)}</div>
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
                              aria-current={beside?.study === study.study_id && beside.item === c.id ? "true" : undefined}
                              title={cellSays(r, labels)}
                              onClick={() => show({ study: study.study_id, item: c.id })}
                            >
                              <CellFace record={r} label={labels.get(r.judgement) ?? r.judgement} />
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
          <p className="hint">
            Outlined: needs you. <strong>!</strong> the quote was not found, or is on another page. <strong>n/r</strong> not reported in
            the paper. <strong>?</strong> the agent could not judge.
          </p>
          <details className="more-counts">
            <summary>What each criterion asks</summary>
            <dl className="criteria-key">
              {columns.map((c) => (
                <div key={c.id}>
                  <dt>{c.id}</dt>
                  <dd>{c.text}</dd>
                </div>
              ))}
            </dl>
          </details>
          <p className="hint keys">
            Choose a cell to see its quote. <kbd>j</kbd> <kbd>k</kbd> next / previous judgement that needs you · <kbd>c</kbd> confirm ·{" "}
            <kbd>Esc</kbd> close the paper
          </p>
        </section>
        {inHand && (
          <JudgementBeside
            box={side}
            tool={view.tool}
            record={inHand.record}
            criterion={criterionOf(view.tool, inHand.record)}
            papers={papers}
            title={title(inHand.study)}
            canConfirm={canConfirmBeside}
            busy={busy}
            editable={canAct}
            named={named}
            refused={refusedBeside?.of === `${inHand.study.study_id} ${inHand.record.item_id}` ? refusedBeside.why : null}
            onConfirm={confirmBeside}
            onPaper={(edit) => setOpen({ study: inHand.study.study_id, item: inHand.record.item_id, edit })}
          >
            <h3>This study</h3>
            <p className="hint">
              {inHand.study.design ?? "No design yet"} · {studyState(inHand.study)}
            </p>
            {studyMore(inHand.study)}
          </JudgementBeside>
        )}
        </div>
        )}
        </>
      )}
      {open && opened && (
        <JudgementPanel
          key={`${open.study} ${open.item} ${opened.record.id}`}
          startEditing={open.edit ?? false}
          slug={slug}
          tool={view.tool}
          study={opened.study}
          record={opened.record}
          criterion={criterionOf(view.tool, opened.record)}
          papers={papers}
          title={title(opened.study)}
          editable={editable}
          named={named}
          busy={busy}
          onClose={() => setOpen(null)}
          onStep={step}
          onConfirm={() => record(() => api.confirmJudgement(slug, person.trim(), open.study, open.item), "Confirmed.", true)}
          onOverride={(input) => override(open, input)}
        />
      )}
    </div>
  );
}

/** The judgement in hand beside the grid: confirm it here, or open the paper at its quote. */
function JudgementBeside({
  box,
  tool,
  record,
  criterion,
  papers,
  title,
  canConfirm,
  busy,
  editable,
  named,
  refused,
  onConfirm,
  onPaper,
  children,
}: {
  box: RefObject<HTMLElement | null>;
  tool: AppraisalTool;
  record: AppraisalRecord;
  criterion: AppraisalCriterion;
  papers: Map<string, Paper>;
  title: string;
  canConfirm: boolean;
  busy: boolean;
  editable: boolean;
  named: boolean;
  /** Why the server refused the confirmation, shown beside the judgement. */
  refused: string | null;
  onConfirm: () => void;
  /** Open the paper at the quote; `edit` on the person's own judgement. */
  onPaper: (edit: boolean) => void;
  /** What concerns the whole study. */
  children: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const pressed = useRef(false); // Confirm was pressed here: it is disabled while saving, which drops focus
  useEffect(() => {
    if (pressed.current && (document.activeElement === null || document.activeElement === document.body)) heading.current?.focus();
    pressed.current = false;
  }, [record.id]);
  return (
    <section className="judgement-beside" aria-label="The judgement in hand" ref={box}>
      <p className="eyebrow">
        {criterion.id} · {title}
      </p>
      <h2 ref={heading} tabIndex={-1}>
        {criterion.text}
      </h2>
      <JudgementFacts tool={tool} record={record} papers={papers} />
      {refused && (
        <p className="error" role="alert">
          {refused}
        </p>
      )}
      <div className="actions">
        {editable && isOpen(record) && !isGap(record) && (
          <button
            type="button"
            className="approve"
            disabled={!canConfirm}
            onClick={() => {
              pressed.current = true;
              onConfirm();
            }}
          >
            Confirm <kbd aria-hidden="true">c</kbd>
          </button>
        )}
        {editable && (
          <button type="button" className="secondary" disabled={!named || busy} onClick={() => onPaper(true)}>
            {isGap(record) ? "Give your judgement" : "Change it"}
          </button>
        )}
      </div>
      <button type="button" className="link" onClick={() => onPaper(false)}>
        Show it in the paper
      </button>
      <div className="study-beside">{children}</div>
    </section>
  );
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
  startEditing,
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
  /** Open on the person's own judgement ("Change it" beside the grid). */
  startEditing: boolean;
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
  const [editing, setEditing] = useState<OverrideDraft | null>(
    (gap || startEditing) && editable ? { judgement: "", reason: "", quote: record.quote ?? "", page: record.page ?? 1 } : null,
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
  const fact = quoteFact(tool, record, report);
  // what a person had decided before the send-back, shown only beside the agent's new draft (#395)
  const earlier = isOpen(record) ? (record.earlier ?? null) : null;
  const earlierReport = earlier?.paper_id ?? null;
  const typed = isTyped(editing);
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
            <JudgementFacts
              tool={tool}
              record={record}
              papers={papers}
              start={
                editable && earlier && (
                  <StartFrom
                    disabled={!named || busy}
                    typed={typed}
                    onStart={() => {
                      setRefused(null);
                      // the quote belongs to the report it was taken from, which the save cites
                      if (earlier.quote !== null && earlierReport !== null) setReport(earlierReport);
                      setEditing(draftOf(earlier, shownPage));
                    }}
                  />
                )
              }
            />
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
              <OverrideForm
                tool={tool}
                reports={study.report_ids}
                papers={papers}
                draft={editing}
                onDraft={setEditing}
                report={report}
                onReport={setReport}
                disabled={!named || busy}
                onSave={(input) => void onOverride(input).then(setRefused)}
              />
            )}
            {!named && editable && <p className="hint">{cannot("confirm judgements")}</p>}
          </section>
          <PaperSource
            slug={slug}
            paper={paper}
            answer={fact}
            choice={`${record.id} ${report}`}
            canTake={editable && needsQuote(tool, editing)}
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
