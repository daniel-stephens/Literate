// The Review stage (SPEC §3.8, §3.9 screen 4): the answer grid, papers × questions. Each cell is
// the answer that stands, its quote check and who checked it; what needs the person and failed
// quote checks come first. A cell opens the evidence panel: the quote highlighted in the paper's
// text at the cited page, with Verify, Correct and Not reported. Approve and Send back stay in the
// decision dock; this page says what still blocks approval.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Paper, type ProjectStatus } from "./api";
import EvidencePanel, { type AnswerInput } from "./EvidencePanel";
import { Working } from "./PaperUpload";
import { useJob } from "./useJob";
import { Blockers, Chips, Steps, count, typing } from "./Workbench";
import {
  CHECK_WORDS,
  REVIEW_CHIPS,
  nextCell,
  reviewFacts,
  reviewReadiness,
  reviewRows,
  rowMatches,
  type CellRef,
  type ReviewChip,
  type ReviewFacts,
  type ReviewRow,
} from "./reviewView";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped by the stage view whenever something changed on the server. */
  revision: number;
  onChanged: () => void;
}

/** The cell before ``current`` that needs the person: ``nextCell`` on the grid read backwards. */
function previousCell(rows: ReviewRow[], current: CellRef | null): CellRef | null {
  const reversed = [...rows].reverse().map((r) => ({ ...r, cells: [...r.cells].reverse() }));
  return nextCell(reversed, current);
}

export default function ReviewPage({ slug, person, status, revision, onChanged }: Props) {
  const [facts, setFacts] = useState<ReviewFacts | null>(null);
  const [papers, setPapers] = useState<Paper[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [chip, setChip] = useState<ReviewChip | null>(null);
  const [open, setOpen] = useState<CellRef | null>(null);
  // the answers table over the whole window; Esc leaves it (once no evidence panel is open)
  const [full, setFull] = useState(false);
  useEffect(() => {
    if (!full || open !== null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setFull(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [full, open]);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const current = status.checkpoint === "review";
  const editable = current && status.status !== "approved";
  const named = person.trim() !== "";

  useEffect(() => {
    let live = true;
    Promise.all([api.draft(slug, "review"), api.papers(slug)])
      .then(([draft, library]) => {
        if (!live) return;
        setFacts(reviewFacts(draft));
        setPapers(library.papers);
      })
      .catch((err: Error) => {
        if (live) setError(err.message);
      });
    return () => {
      live = false;
    };
  }, [slug, revision, reload]);

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(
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
  // the table's own scroll box fills what the page shows of the stage, so its header and its
  // horizontal scrollbar are on screen together once the table is scrolled into view
  const gridCard = useRef<HTMLElement>(null);
  const hasRows = rows.length > 0;
  useEffect(() => {
    const card = gridCard.current;
    const stage = card?.closest<HTMLElement>(".stage-scroll");
    if (!card || !stage) return;
    // less the sticky decision bar at the stage's foot, which would cover the table's last rows
    const fit = () => {
      const dock = stage.querySelector<HTMLElement>(":scope > .dock");
      card.style.setProperty("--grid-room", `${stage.clientHeight - (dock?.offsetHeight ?? 0)}px`);
    };
    fit();
    if (typeof ResizeObserver === "undefined") return; // older browsers and tests: sized once
    const watch = new ResizeObserver(fit);
    watch.observe(stage);
    return () => watch.disconnect();
  }, [hasRows]);
  const anyNeeds = rows.some((r) => r.needsYou);
  const shownChip: ReviewChip = chip ?? (anyNeeds ? "needs" : "all");
  const shown = rows.filter((r) => rowMatches(r, shownChip));
  const openRow = open ? rows.find((r) => r.paper.id === open.paper) ?? null : null;
  const openCell = openRow?.cells.find((c) => c.question.id === open?.question) ?? null;

  function step(direction: 1 | -1) {
    const next = direction === 1 ? nextCell(rows, open) : previousCell(rows, open);
    if (next) setOpen(next);
  }

  async function act(work: () => Promise<unknown>, message: string) {
    if (!open) return;
    const done = open;
    setBusy(true);
    setError(null);
    try {
      await work();
      setNotice(message);
      setOpen(nextCell(rows, done) ?? done); // on to the next answer that needs the person
      setReload((n) => n + 1);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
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
  const keys = useRef({ step, verify, close: () => setOpen(null), canVerify: false });
  useEffect(() => {
    keys.current = {
      step,
      verify,
      close: () => setOpen(null),
      canVerify: editable && named && !busy && openCell?.answer?.source === "agent" && !openCell.blind,
    };
  });
  useEffect(() => {
    if (open === null) return;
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
  }, [open]);

  if (facts === null || papers === null) {
    return error ? (
      <p className="error" role="alert">
        {error}
      </p>
    ) : (
      <p className="quiet">Loading the answers…</p>
    );
  }

  const ready = reviewReadiness(rows, facts);
  return (
    <div className="screen-page review-page">
      <Progress rows={rows} facts={facts} />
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
      {current && (
        <Controls
          status={status}
          ready={ready}
          answered={rows.filter((r) => r.cells.every((c) => c.answer)).length}
          papers={rows.length}
          named={named}
          busy={busy}
          running={jobId !== null}
          onRun={() => {
            setError(null);
            api
              .run(slug, "review")
              .then((job) => setJobId(job.job_id))
              .catch((err: Error) => setError(err.message));
          }}
          onSubmit={() => {
            setBusy(true);
            api
              .submit(slug, "review", person.trim())
              .then(() => {
                setNotice("Submitted. Approve the review below.");
                onChanged();
              })
              .catch((err: Error) => setError(err.message))
              .finally(() => setBusy(false));
          }}
        />
      )}
      {rows.length === 0 ? (
        <p className="quiet">No paper is included, so there is nothing to review.</p>
      ) : (
        <section ref={gridCard} className={`grid-card${full ? " full" : ""}`} aria-label="Answers">
          <div className="grid-tools">
            <Chips
              chips={REVIEW_CHIPS}
              chosen={shownChip}
              count={(id) => rows.filter((r) => rowMatches(r, id)).length}
              onChoose={setChip}
            />
            <button type="button" className="secondary small" aria-pressed={full} onClick={() => setFull((on) => !on)}>
              {full ? "Exit full screen" : "Full screen"}
            </button>
          </div>
          {shown.length === 0 ? (
            <p className="quiet">{shownChip === "needs" ? "Nothing waits for you." : "No papers here."}</p>
          ) : (
            <Grid rows={shown} onOpen={setOpen} />
          )}
          <p className="hint keys">
            Open a cell to see its quote in the paper. In the panel: <kbd>j</kbd> <kbd>k</kbd> next / previous answer that
            needs you · <kbd>v</kbd> verify · <kbd>Esc</kbd> close
          </p>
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
          onClose={() => setOpen(null)}
          onVerify={verify}
          onAnswer={save}
          onStep={step}
        />
      )}
    </div>
  );
}

function Progress({ rows, facts }: { rows: ReviewRow[]; facts: ReviewFacts }) {
  const cal = facts.calibration;
  const sample = cal?.sample.length ?? 0;
  const checked = cal ? sample - cal.unchecked.length - cal.unanswered.length : 0;
  const answered = rows.filter((r) => r.cells.every((c) => c.answer)).length;
  const due = facts.checks_due.length;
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
            body: due === 0 ? "No checks due" : `${count(due, "answer")} ${due === 1 ? "needs" : "need"} your check`,
            done: due === 0 && rows.length > 0 && answered === rows.length,
          },
        ]}
      />
      <div className="screen-totals" aria-label="Quote checks">
        <span className="tally include">{tally.exact} exact</span>
        <span className="tally include">{tally.fuzzy} close match</span>
        <span className="tally unsure">{tally.wrong_page} wrong page</span>
        <span className="tally exclude">{tally.not_found} not found</span>
        <span className="tally">{tally.none} not reported</span>
        <span className="tally">{tally.people} checked by people</span>
      </div>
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
  onRun: () => void;
  onSubmit: () => void;
}) {
  if (running) return <Working text="The agent is answering each question with a quote and a page…" />;
  if (status.status === "awaiting_review") {
    const blockers = [
      ready.unanswered.length > 0 &&
        `${count(ready.unanswered.length, "paper")} without an answer to every question`,
      ready.calibration.length > 0 &&
        `${count(ready.calibration.length, "calibration paper")} not answered by the agent or not checked by you`,
      ready.due.length > 0 && `${count(ready.due.length, "answer")} ${ready.due.length === 1 ? "needs" : "need"} your check`,
    ].filter(Boolean) as string[];
    return <Blockers blockers={blockers} ready="Every included paper is answered and every required check is done." />;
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
        <button type="button" disabled={!named || busy} onClick={onRun}>
          {resume ? "Resume the review agent" : "Run the review agent"}
        </button>
        {ready.allByPerson && (
          <button type="button" className="secondary" disabled={!named || busy} onClick={onSubmit}>
            Submit my review
          </button>
        )}
      </div>
      {!ready.allByPerson && (
        <p className="hint">Or answer every question yourself: once each one has your answer, you can submit without the agent.</p>
      )}
    </section>
  );
}

function Grid({ rows, onOpen }: { rows: ReviewRow[]; onOpen: (cell: CellRef) => void }) {
  const questions = rows[0]?.cells.map((c) => c.question) ?? [];
  return (
    <div className="grid-scroll">
      <table className="answer-grid">
        <thead>
          <tr>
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
        <tbody>
          {rows.map((row) => (
            <tr key={row.paper.id}>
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
                      aria-label={`${cell.question.id} for ${row.paper.title}${cell.needsYou ? ", needs your check" : ""}`}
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
          ))}
        </tbody>
      </table>
    </div>
  );
}
