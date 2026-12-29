// The Review stage (SPEC §3.8, §3.9 screen 4): the workspace, one paper beside its answers
// (PaperReview.tsx), and the answer grid, papers × questions. Each cell is the answer that stands,
// its quote check and who checked it; what needs the person and failed quote checks come first.
// A cell opens the evidence panel: the quote highlighted in the paper's
// text at the cited page, with Verify, Correct and Not reported. Approve and Send back stay in the
// decision dock; this page says what still blocks approval.
import { useCanAct, useRunWait, cannot } from "../../access";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useVisibleRows } from "../../components/visibleRows";
import { NEEDS_CHECK } from "../../components/focus";
import { api, type ProjectStatus } from "../../api";
import EvidencePanel, { type AnswerInput } from "./EvidencePanel";
import { Working } from "../../PaperUpload";
import LoadingWork from "../../components/LoadingWork";
import PaperReview from "./PaperReview";
import { CostEstimate } from "../../CostEstimate";
import { useLoad } from "../../data/useLoad";
import { useJob } from "../../useJob";
import { Blockers, Chips, MoreCounts, Steps, count, typing } from "../../Workbench";
import {
  CHECK_WORDS,
  REVIEW_CHIPS,
  nextCell,
  reviewFacts,
  reviewReadiness,
  reviewRows,
  rowMatches,
  type CellRef,
  type PaperOnScreen,
  type ReviewChip,
  type ReviewFacts,
  type ReviewReadiness,
  type ReviewRow,
} from "../../reviewView";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped by the stage view whenever something changed on the server. */
  revision: number;
  onChanged: () => void;
  /** False while the page is kept mounted but hidden behind another stage: its keys are off. */
  active?: boolean;
  /** Told whether an answer or a note is being typed and not saved, so the page is kept (#316). */
  onUnsaved?: (unsaved: boolean) => void;
  /** Told the paper the workspace shows, null when it shows none (H5-12). */
  onPaper?: (paper: PaperOnScreen | null) => void;
}

/** The cell before ``current`` that needs the person: ``nextCell`` on the grid read backwards. */
function previousCell(rows: ReviewRow[], current: CellRef | null): CellRef | null {
  const reversed = [...rows].reverse().map((r) => ({ ...r, cells: [...r.cells].reverse() }));
  return nextCell(reversed, current);
}

type Layout = "papers" | "table";
const LAYOUT_KEY = "literate.review.layout";

/** The view this browser last chose; by paper when none or when storage is unavailable. */
function savedLayout(): Layout {
  try {
    return localStorage.getItem(LAYOUT_KEY) === "table" ? "table" : "papers";
  } catch {
    return "papers";
  }
}

export default function ReviewPage({ slug, person, status, revision, onChanged, active = true, onUnsaved, onPaper }: Props) {
  // what an action or a finished run said (a failure, or what to do next); a failed load is
  // `loaded.error`
  const [said, setSaid] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [chip, setChip] = useState<ReviewChip | null>(null);
  const [open, setOpen] = useState<CellRef | null>(null);
  const [layout, setLayout] = useState<Layout>(savedLayout);
  // the summary table over the whole window (H9-1c); Esc leaves it, once no evidence panel is open
  const [full, setFull] = useState(false);
  const tableFull = full && layout === "table";
  useEffect(() => {
    if (!tableFull || open !== null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setFull(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tableFull, open]);
  const [editOpen, setEditOpen] = useState(false); // an open edit in the workspace holds the view
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // a check the server refused, with the cell it was made on (#738)
  const [refused, setRefused] = useState<{ cell: CellRef; message: string } | null>(null);
  // unsaved work in the open evidence panel (#316): what it last said, and what the person was
  // doing when asked whether to leave it
  const unsaved = useRef({ any: false, note: false });
  const [panelUnsaved, setPanelUnsaved] = useState(false);
  const [saves, setSaves] = useState(0); // checks recorded from the panel
  const [leaving, setLeaving] = useState<(() => void) | null>(null);
  const noteUnsaved = useCallback((any: boolean, note: boolean) => {
    unsaved.current = { any, note };
    if (!any) setLeaving(null);
    setPanelUnsaved(any);
  }, []);
  // the stage view keeps this page while work is unsaved in either layout
  const anyUnsaved = panelUnsaved || editOpen;
  useEffect(() => {
    onUnsaved?.(anyUnsaved);
    return () => onUnsaved?.(false);
  }, [anyUnsaved, onUnsaved]);
  const [reload, setReload] = useState(0);

  const current = status.checkpoint === "review";
  const editable = current && status.status !== "approved";
  const named = useCanAct(person);

  // the answers and the library, read together (H14-2a's loader): a reload keeps what is on
  // screen until the new answer arrives, and a failed one keeps it and says why
  const loaded = useLoad(
    `review:${slug}`,
    async () => {
      const [draft, library] = await Promise.all([api.draft(slug, "review"), api.papers(slug)]);
      return { facts: reviewFacts(draft), papers: library.papers };
    },
    { revision: revision + reload },
  );
  const facts = loaded.data?.facts ?? null;
  const papers = loaded.data?.papers ?? null;
  const error = said ?? loaded.error;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setSaid(
      message && message.includes("needs_verification")
        ? "The agent answered the calibration papers. Check every answer on the calibration papers (marked Calibration), or give it again where asked, then run the agent again for the rest."
        : message,
    );
    onChanged();
  });

  useEffect(() => {
    if (notice === null) return;
    const timer = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(timer);
  }, [notice]);

  const rows = useMemo(() => (facts && papers ? reviewRows(papers, facts) : []), [facts, papers]);
  const anyNeeds = rows.some((r) => r.needsYou);
  const shownChip: ReviewChip = chip ?? (anyNeeds ? "needs" : "all");
  const shown = rows.filter((r) => rowMatches(r, shownChip));
  const [asked, setAsked] = useState(0); // clicks on "Go to the next", paper by paper
  const openRow = open ? rows.find((r) => r.paper.id === open.paper) ?? null : null;
  const openCell = openRow?.cells.find((c) => c.question.id === open?.question) ?? null;

  function step(direction: 1 | -1) {
    const next = direction === 1 ? nextCell(rows, open) : previousCell(rows, open);
    if (next) openCellAt(next);
  }

  /** Open a cell's evidence; a refusal shown for the cell before it is not this cell's. */
  function openCellAt(cell: CellRef) {
    guarded(() => {
      setRefused(null);
      setOpen(cell);
    });
  }

  /** Close the evidence; a refusal it showed stays, and is then shown on the page. Asked again
   * while the question is up (a second Escape, or Close), the person stays. */
  const closePanel = () => (leaving ? setLeaving(null) : guarded(() => setOpen(null)));

  /** Do what leaves the open evidence, asking first when an answer or a note is not saved (#316). */
  function guarded(leave: () => void) {
    if (open !== null && unsaved.current.any) setLeaving(() => leave);
    else leave();
  }

  const openNow = useRef(open); // the cell whose panel is up, for a check that finishes later
  useEffect(() => {
    openNow.current = open;
  });

  async function act(work: () => Promise<unknown>, message: string) {
    if (!open) return;
    const done = open;
    setBusy(true);
    setSaid(null);
    setRefused(null);
    try {
      await work();
      setNotice(message);
      // the person may have moved to another answer while this one was being recorded: that
      // panel, and what is typed in it, is left alone
      const still = openNow.current?.paper === done.paper && openNow.current?.question === done.question;
      if (still) setSaves((n) => n + 1); // the panel's form, if it stays, closes: its answer is recorded
      // on to the next answer that needs the person, unless a note typed here is not saved yet
      if (still && !unsaved.current.note) setOpen(nextCell(rows, done) ?? done);
      setReload((n) => n + 1);
      onChanged();
    } catch (err) {
      // kept with its cell: the panel of another cell, opened meanwhile, does not show it
      setRefused({ cell: done, message: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  function chooseLayout(next: Layout) {
    setFull(false); // full screen is the table's: coming back to it later does not take the window
    setLayout(next);
    setChip(null);
    try {
      localStorage.setItem(LAYOUT_KEY, next);
    } catch {
      // the choice just lasts until the page is closed
    }
  }

  /** Records from a paper card; the error comes back to show beside the answer. */
  async function record(work: () => Promise<unknown>, message: string): Promise<string | null> {
    setBusy(true);
    try {
      await work();
      setNotice(message);
      setReload((n) => n + 1);
      onChanged();
      return null;
    } catch (err) {
      return (err as Error).message;
    } finally {
      setBusy(false);
    }
  }

  function verify() {
    if (!open) return;
    void act(() => api.verify(slug, person.trim(), open.paper, open.question), "Verified.");
  }

  function save(input: AnswerInput) {
    if (!open) return;
    void act(
      () => api.answers(slug, person.trim(), [{ paper: open.paper, question: open.question, ...input }]),
      input.found ? "Your answer is recorded and quote-checked." : "Recorded as not reported.",
    );
  }

  // keyboard while the panel is open: j/k next / previous answer that needs you, v verify, Esc close
  const keys = useRef({ step, verify, close: closePanel, canVerify: false });
  useEffect(() => {
    keys.current = {
      step,
      verify,
      close: closePanel,
      canVerify: editable && named && !busy && openCell?.answer?.source === "agent" && !openCell.blind,
    };
  });
  useEffect(() => {
    if (open === null || !active) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && typing(event)) {
        (event.target as HTMLElement).blur(); // leave the field; a second Esc closes the panel
        return;
      }
      if (event.key === "Escape") return keys.current.close();
      if (typing(event)) return;
      const key = event.key.toLowerCase();
      if (key === "j") keys.current.step(1);
      else if (key === "k") keys.current.step(-1);
      else if (key === "v" && keys.current.canVerify) keys.current.verify();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, active]);

  if (facts === null || papers === null) {
    return error ? (
      <p className="error" role="alert">
        {error}
      </p>
    ) : (
      <LoadingWork text="Loading the answers…" />
    );
  }

  const ready = reviewReadiness(rows, facts);
  // what an action answered, or why it was refused
  // the refusal of the cell whose panel is up (the same condition the panel renders on)
  const panelRefusal =
    refused !== null && open !== null && openRow !== null && openCell !== null && refused.cell.paper === open.paper && refused.cell.question === open.question
      ? refused.message
      : null;
  const messages = (
    <>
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
      {/* a refused check is said by the evidence panel while that cell's panel is up: the page is
          behind it (#738). Otherwise it is said here. */}
      {refused && panelRefusal === null && (
        <p className="error" role="alert">
          {refused.message}
        </p>
      )}
    </>
  );

  return (
    <div className="screen-page review-page">
      <Progress rows={rows} facts={facts} ready={ready} />
      {/* over the whole window the table covers the page: the messages are shown inside it */}
      {!tableFull && messages}
      {current && (
        <Controls
          status={status}
          ready={ready}
          answered={rows.filter((r) => r.cells.every((c) => c.answer)).length}
          papers={rows.length}
          named={named}
          busy={busy}
          running={jobId !== null}
          next={
            anyNeeds && (
              <button type="button" className="link" disabled={editOpen || busy} onClick={() => (layout === "papers" ? setAsked((n) => n + 1) : step(1))}>
                Go to the next
              </button>
            )
          }
          onRun={() => {
            setSaid(null);
            api
              .run(slug, "review")
              .then((job) => setJobId(job.job_id))
              .catch((err: Error) => setSaid(err.message));
          }}
          onSubmit={() => {
            setBusy(true);
            api
              .submit(slug, "review", person.trim())
              .then(() => {
                setNotice("Submitted. Approve the review below.");
                onChanged();
              })
              .catch((err: Error) => setSaid(err.message))
              .finally(() => setBusy(false));
          }}
        />
      )}
      {current && status.status !== "approved" && status.status !== "awaiting_review" && (
        <CostEstimate slug={slug} run="review" running={jobId !== null || status.status === "drafting"} />
      )}
      {rows.length === 0 ? (
        <p className="quiet">No paper is included, so there is nothing to review.</p>
      ) : (
        <section className={`grid-card${tableFull ? " full" : ""}`} aria-label="Answers">
          <div className="review-layout" role="group" aria-label="View">
            <button type="button" className={`chip-button${layout === "papers" ? " chosen" : ""}`} aria-pressed={layout === "papers"} onClick={() => chooseLayout("papers")}>
              Paper by paper
            </button>
            <button type="button" className={`chip-button${layout === "table" ? " chosen" : ""}`} aria-pressed={layout === "table"} disabled={editOpen || busy} onClick={() => chooseLayout("table")}>
              Summary table
            </button>
          </div>
          {tableFull && messages}
          {layout === "table" && (
            <div className="grid-tools">
              <Chips
                chips={REVIEW_CHIPS}
                chosen={shownChip}
                count={(id) => rows.filter((r) => rowMatches(r, id)).length}
                onChoose={setChip}
              />
              <button type="button" className="secondary small" onClick={() => setFull((on) => !on)}>
                {full ? "Exit full screen" : "Full screen"}
              </button>
            </div>
          )}
          {layout === "papers" ? (
            <PaperReview
              rows={rows}
              asked={asked}
              onEditing={setEditOpen}
              // kept mounted behind another stage, its paper is not on screen
              onPaper={active ? onPaper : undefined}
              slug={slug}
              person={person}
              editable={editable}
              named={named}
              busy={busy}
              onVerify={(cell) => record(() => api.verify(slug, person.trim(), cell.paper, cell.question), "Accepted.")}
              onSave={(cell, input) =>
                record(
                  () => api.answers(slug, person.trim(), [{ paper: cell.paper, question: cell.question, ...input }]),
                  input.found ? "Your answer is recorded and quote-checked." : "Recorded as not reported.",
                )
              }
            />
          ) : shown.length === 0 ? (
            <p className="quiet">{shownChip === "needs" ? "Nothing waits for you." : "No papers here."}</p>
          ) : (
            <Grid rows={shown} onOpen={openCellAt} open={open?.paper ?? null} />
          )}
          {layout === "papers" && editable && !named && <p className="hint">{cannot("check answers")}</p>}
          {layout === "table" && (
            <p className="hint keys">
              Open a cell to see its quote in the paper. In the panel: <kbd>j</kbd> <kbd>k</kbd> next / previous answer that
              needs you · <kbd>v</kbd> verify · <kbd>Esc</kbd> close
            </p>
          )}
        </section>
      )}
      {open && openRow && openCell && (
        <EvidencePanel
          key={`${open.paper} ${open.question}`}
          slug={slug}
          paper={openRow.paper}
          question={openCell.question}
          answer={openCell.answer}
          needsYou={openCell.needsYou}
          inSample={openRow.inSample}
          blind={openCell.blind}
          again={openCell.again}
          editable={editable}
          named={named}
          busy={busy}
          person={person}
          error={panelRefusal}
          onUnsaved={noteUnsaved}
          saved={saves}
          leaving={
            leaving && {
              leave: () => {
                setLeaving(null);
                unsaved.current = { any: false, note: false }; // the panel it described is going
                leaving();
              },
              stay: () => setLeaving(null),
            }
          }
          onClose={closePanel}
          onVerify={verify}
          onAnswer={save}
          onStep={step}
        />
      )}
    </div>
  );
}

function Progress({ rows, facts, ready }: { rows: ReviewRow[]; facts: ReviewFacts; ready: ReviewReadiness }) {
  const cal = facts.calibration;
  const sample = cal?.sample.length ?? 0;
  const checked = cal ? sample - cal.unchecked.length - cal.unanswered.length : 0;
  const answered = rows.filter((r) => r.cells.every((c) => c.answer)).length;
  // what is left for the person, as "Before you can approve" has it: the two cannot disagree (#940)
  const due = ready.due.length;
  const papers = ready.calibrationToCheck.length;
  const waiting = [
    papers > 0 && count(papers, "calibration paper"),
    due > 0 && count(due, "answer"),
  ].filter(Boolean);
  const manual = !facts.answers.some((a) => a.source === "agent") && facts.answers.length > 0;
  const tally = { exact: 0, fuzzy: 0, wrong_page: 0, not_found: 0, none: 0, people: 0 };
  for (const a of facts.answers) {
    if (a.quote_check) tally[a.quote_check] += 1;
    else tally.none += 1;
    if (a.source === "person") tally.people += 1;
  }
  return (
    <section className="screen-progress" aria-label="Review progress">
      <Steps
        steps={[
          {
            title: "Calibrate",
            body: manual || cal === null ? "Not needed yet: no agent answers" : `${checked} of ${count(sample, "sample paper")} checked by you`,
            done: manual || (cal !== null && sample > 0 && checked === sample),
          },
          {
            title: "Agent answers",
            body: `${answered} of ${count(rows.length, "included paper")} answered`,
            done: rows.length > 0 && answered === rows.length,
          },
          {
            title: "You check",
            body: waiting.length === 0 ? (ready.clear ? "No checks due" : "No checks due yet") : `${waiting.join(" and ")} ${papers + due === 1 ? "needs" : "need"} your check`,
            done: rows.length > 0 && ready.clear,
          },
        ]}
      />
      <MoreCounts label="Quote checks">
        <div className="screen-totals" aria-label="Quote checks">
          <span className="tally include">{tally.exact} exact</span>
          <span className="tally include">{tally.fuzzy} close match</span>
          <span className="tally unsure">{tally.wrong_page} wrong page</span>
          <span className="tally exclude">{tally.not_found} not found</span>
          <span className="tally">{tally.none} not reported</span>
          <span className="tally">{tally.people} checked by people</span>
        </div>
      </MoreCounts>
      {cal && cal.compared > 0 && (
        <div className="calibration" aria-label="Calibration result">
          <p>
            <strong>Calibration:</strong> the agent's answers matched yours on{" "}
            {cal.agreement === null ? "–" : `${Math.round(cal.agreement * 100)}%`} of {count(cal.compared, "answer")} on the sample
            papers.
          </p>
        </div>
      )}
    </section>
  );
}

function Controls({
  status,
  ready,
  answered,
  papers,
  named,
  busy,
  running,
  next,
  onRun,
  onSubmit,
}: {
  status: ProjectStatus;
  ready: ReturnType<typeof reviewReadiness>;
  answered: number;
  papers: number;
  named: boolean;
  busy: boolean;
  running: boolean;
  /** Opens the next answer that needs the person, when one does. */
  next: ReactNode;
  onRun: () => void;
  onSubmit: () => void;
}) {
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  if (running) return <Working text="The agent is answering each question with a quote and a page…" />;
  if (status.status === "awaiting_review") {
    const blockers = [
      ready.unanswered.length > 0 &&
        `${count(ready.unanswered.length, "paper")} without an answer to every question`,
      ready.calibration.length > 0 &&
        `${count(ready.calibration.length, "calibration paper")} not answered by the agent or not checked by you`,
      ready.due.length > 0 && `${count(ready.due.length, "answer")} ${ready.due.length === 1 ? "needs" : "need"} your check`,
    ].filter(Boolean) as string[];
    return <Blockers blockers={blockers} ready="Every included paper is answered and every required check is done." action={next} />;
  }
  if (status.status === "approved") return null;
  const waiting = ready.calibration.length > 0 && answered > 0;
  const resume = status.status === "drafting" && answered > 0;
  return (
    <section className="screen-controls" aria-label="Reviewing">
      <p>
        {waiting
          ? "The agent answered the calibration papers first. Check every answer on the calibration papers (marked Calibration), or give it again where asked, then run it again for the rest."
          : resume
            ? `The agent answered ${answered} of ${count(papers, "paper")} before it stopped. Resume to answer the rest.`
            : "The agent answers every question for each included paper, with a quote and a page, and each quote is checked against the paper."}
      </p>
      <div className="actions">
        <button type="button" disabled={!named || busy || runWait !== null} title={runWait ?? undefined} onClick={onRun}>
          {resume ? "Resume the review agent" : "Run the review agent"}
        </button>
        {ready.allByPerson && (
          <button type="button" className="secondary" disabled={!named || busy} onClick={onSubmit}>
            Submit my review
          </button>
        )}
        {next}
      </div>
      {!ready.allByPerson && (
        <p className="hint">Or answer every question yourself: once each one has your answer, you can submit without the agent.</p>
      )}
    </section>
  );
}

function Grid({ rows, onOpen, open }: { rows: ReviewRow[]; onOpen: (cell: CellRef) => void; open: string | null }) {
  const questions = rows[0]?.cells.map((c) => c.question) ?? [];
  // a grid of thousands of papers draws only the rows near its view (H14-3b). The paper whose cell
  // opened the panel stays drawn while it is open and after: the panel gives focus back to that
  // cell when it closes (#762), even after stepping to other papers with j and k
  const [kept, setKept] = useState<string | null>(null);
  const [wasOpen, setWasOpen] = useState(false);
  if ((open !== null) !== wasOpen) {
    setWasOpen(open !== null);
    if (open !== null) setKept(open);
  }
  const { ref: rowsRef, pieces } = useVisibleRows(rows.length, { rowHeight: 72, keep: rows.findIndex((r) => r.paper.id === kept) });
  return (
    <div className="grid-scroll">
      <table className="answer-grid" aria-rowcount={rows.length + 1}>
        <thead>
          <tr aria-rowindex={1}>
            <th scope="col" className="paper-col">
              Paper
            </th>
            {questions.map((q) => (
              <th key={q.id} scope="col" title={q.text}>
                <span className="crit-id">{q.id}</span>
                <span className="q-text">{q.text}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody ref={rowsRef as RefObject<HTMLTableSectionElement>}>
          {pieces.map((piece) => {
            if (!("row" in piece)) {
              return (
                <tr key={piece.key} data-spacer="true" aria-hidden="true">
                  <td colSpan={questions.length + 1} style={{ height: piece.room, padding: 0, border: 0 }} />
                </tr>
              );
            }
            const row = rows[piece.row];
            return (
              <tr key={row.paper.id} aria-rowindex={piece.row + 2}>
                <th scope="row" className="paper-col">
                  <span className="queue-title">{row.paper.title}</span>
                  <span className="queue-meta">
                    {row.paper.year && <span>{row.paper.year}</span>}
                    {row.inSample && <span className="chip">Calibration</span>}
                    {row.hasNote && <span className="chip">Note</span>}
                  </span>
                </th>
                {row.cells.map((cell) => {
                  const a = cell.answer;
                  return (
                    <td key={cell.question.id} className={cell.needsYou ? "needs" : undefined}>
                      <button
                        type="button"
                        className="cell"
                        aria-label={`${cell.question.id} for ${row.paper.title}${cell.needsYou ? NEEDS_CHECK : ""}`}
                        onClick={() => onOpen({ paper: row.paper.id, question: cell.question.id })}
                      >
                        {a === null ? (
                          <span className="quiet">—</span>
                        ) : cell.blind ? (
                          <span className="cell-answer none">Hidden until you answer</span>
                        ) : (
                          <>
                            <span className={`cell-answer${a.found ? "" : " none"}`}>{a.found ? a.answer : "Not reported"}</span>
                            <span className="cell-meta">
                              {a.quote_check && <span className={`qc ${a.quote_check}`}>{CHECK_WORDS[a.quote_check]}</span>}
                              {a.source === "person" ? (
                                <span className="checked" title={`Checked by ${a.verified_by ?? a.by}`}>
                                  ✓ {a.verified_by ?? a.by}
                                </span>
                              ) : (
                                <span className="hint">agent</span>
                              )}
                            </span>
                          </>
                        )}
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
  );
}
