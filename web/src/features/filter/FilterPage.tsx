// The Filter stage (SPEC §3.8, §3.9 screen 3): a screening workbench. The queue lists every
// library paper, what waits for the person first; the panel shows one paper, the agent's
// per-criterion checklist and the person's decision. A calibration paper the person has not
// labelled hides the agent's verdict, so the label is the person's own (rule 5). Approve and
// Send back stay in the decision dock; this page says what still blocks approval.
import { useCanAct, useRunWait, cannot } from "../../access";
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { useVisibleRows } from "../../components/visibleRows";
import { api, type Paper, type ProjectStatus } from "../../api";
import { useLoad } from "../../data/useLoad";
import PaperViewer from "../../PaperViewer";
import { MAX_REASON, reasonLength, withCriteria } from "./reasonLines";
import BlindCheck from "./BlindCheck";
import MissRate from "./MissRate";
import ModelCheck from "./ModelCheck";
import { Disagreements, HiddenVerdict, dualBlockers, dualPhase, useDual } from "./DualScreening";
import LearningRounds from "./LearningRounds";
import ScreeningGuide from "./ScreeningGuide";
import { Working } from "../../PaperUpload";
import { CostEstimate } from "../../CostEstimate";
import { useJob } from "../../useJob";
import { Blockers, Chips, Steps, count, typing } from "../../Workbench";
import {
  CHIPS,
  DECISION_WORDS,
  VERDICT_WORDS,
  blind,
  criterionIds,
  criterionValue,
  filterFacts,
  filterRows,
  isConfirmation,
  kappaWords,
  MAX_NOTE,
  matches,
  nextNeeding,
  readiness,
  type Chip,
  type Criterion,
  type DecisionValue,
  type FilterFacts,
  type Row,
} from "./filterView";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped by the stage view whenever something changed on the server. */
  revision: number;
  onChanged: () => void;
  /** The API's message when approving a screening step was refused (H8-4). */
  refusal?: { checkpoint: string; message: string } | null;
}

export default function FilterPage({ slug, person, status, revision, onChanged, refusal = null }: Props) {
  const [failed, setFailed] = useState<string | null>(null); // a run or a decision that failed
  const [notice, setNotice] = useState<string | null>(null);
  const [chip, setChip] = useState<Chip | null>(null); // null: "Needs you" while anything does
  const [selected, setSelected] = useState<string | null>(null);
  const [viewing, setViewing] = useState<Paper | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const current = status.checkpoint === "filter";
  const editable = current && status.status !== "approved";
  const named = useCanAct(person);
  const [dual, dualError] = useDual(slug, revision + reload);
  const blindAll = dual?.dual === true; // a two-reviewer review: every paper decided blind (H8-4)
  const phase = dualPhase(dual, "filter");

  // the screening and the library, loaded again when the review changes and after each action;
  // the queue stays on screen meanwhile
  const screening = useLoad(
    `filter:${slug}`,
    async () => {
      const [draft, library] = await Promise.all([api.draft(slug, "filter"), api.papers(slug)]);
      return { facts: filterFacts(draft), papers: Array.isArray(library?.papers) ? library.papers : [] };
    },
    { revision: revision + reload },
  );
  const facts = screening.data?.facts ?? null;
  const papers = screening.data?.papers ?? null;
  const error = failed ?? screening.error;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setFailed(
      message && message.includes("needs_labels")
        ? `First label the calibration papers (shown under Calibration): ${message.replace(/^.*needs_labels: /, "")}`
        : message,
    );
    onChanged();
  });

  useEffect(() => {
    if (notice === null) return;
    const timer = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(timer);
  }, [notice]);

  const rows = useMemo(() => (facts && papers ? filterRows(papers, facts, blindAll) : []), [facts, papers, blindAll]);
  // a verdict withheld for blind screening; a blind check's (H3-6) keeps its own wording
  const withheld = new Set(blindAll ? (facts?.hidden ?? []) : []);
  const anyNeeds = rows.some((r) => r.needsYou);
  const shownChip: Chip = chip ?? (anyNeeds ? "needs" : "all");
  const shown = rows.filter((r) => matches(r, shownChip));
  const row = rows.find((r) => r.paper.id === selected) ?? shown[0] ?? null;

  async function act(work: () => Promise<unknown>, message: string, after?: () => void) {
    setBusy(true);
    setFailed(null);
    try {
      await work();
      setNotice(message);
      after?.();
      setReload((n) => n + 1);
      onChanged();
    } catch (err) {
      setFailed((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  /** After a decision on ``id``: open the next paper that needs the person, if any. */
  function advance(id: string) {
    const next = nextNeeding(shown.length > 0 ? shown : rows, id);
    if (next !== null) setSelected(next);
  }

  function move(step: number) {
    if (shown.length === 0) return;
    const at = shown.findIndex((r) => r.paper.id === row?.paper.id);
    const next = shown[Math.min(shown.length - 1, Math.max(0, at + step))];
    setSelected(next.paper.id);
  }

  if (facts === null || papers === null) {
    return error ? (
      <p className="error" role="alert">
        {error}
      </p>
    ) : (
      <p className="quiet">Loading the screening…</p>
    );
  }

  const ready = readiness(rows, facts);
  return (
    <div className="screen-page">
      <Progress rows={rows} facts={facts} blindAll={blindAll} onShow={(id, c) => { setChip(c); setSelected(id); }} />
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
          blind={dualBlockers(phase, (paper) => ready.undecided.includes(paper), dualError)}
          sample={facts.calibration.sample.length}
          screened={facts.decisions.length + facts.hidden.length}
          papers={rows.length}
          named={named}
          busy={busy}
          running={jobId !== null}
          onRun={() => {
            setFailed(null);
            api
              .run(slug, "filter")
              .then((job) => setJobId(job.job_id))
              .catch((err: Error) => setFailed(err.message));
          }}
          onSubmit={() => void act(() => api.submit(slug, "filter", person.trim()), "Submitted. Approve the screening below.")}
          onShowCalibration={() => setChip("calibration")}
        />
      )}
      {current && status.status !== "approved" && status.status !== "awaiting_review" && (
        <CostEstimate slug={slug} run="filter" running={jobId !== null || status.status === "drafting"} />
      )}
      {current && facts.check && (
        <BlindCheck
          slug={slug}
          person={person}
          check={facts.check}
          labelled={new Set(rows.filter((r) => r.person !== null).map((r) => r.paper.id))}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          onOpen={(id) => {
            setChip("all");
            setSelected(id);
          }}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
        />
      )}
      {current && !blindAll && (
        <MissRate
          slug={slug}
          person={person}
          check={facts.miss_rate}
          blocked={
            jobId !== null || status.status === "drafting"
              ? "Wait until the agent has finished screening: a sample drawn before then would not count."
              : facts.check?.status === "pending"
                ? "Finish the blind check first."
                : null
          }
          unchecked={rows.filter((r) => r.agent?.decision === "exclude" && r.person === null).length}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          onOpen={(id) => {
            setChip("all");
            setSelected(id);
          }}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
        />
      )}
      {current && !blindAll && <ModelCheck slug={slug} person={person} owner={status.role === "owner"} />}
      {dualError && (
        <p className="error" role="alert">
          {dualError}
        </p>
      )}
      {phase && (
        <Disagreements
          slug={slug}
          person={person}
          phase={phase}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          criteria={facts.criteria}
          editable={editable}
          refusal={refusal?.checkpoint === "filter" ? refusal.message : null}
          onOpen={(id) => {
            setChip("all");
            setSelected(id);
          }}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
        />
      )}
      {current && rows.length > 0 && (
        <LearningRounds
          slug={slug}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          revision={revision + reload}
          onOpen={(id) => {
            setChip("all");
            setSelected(id);
          }}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
        />
      )}
      {rows.length === 0 ? (
        <p className="quiet">The library is empty, so there is nothing to screen.</p>
      ) : (
        <div className="screen-layout">
          <Queue
            rows={rows}
            shown={shown}
            chip={shownChip}
            selected={row?.paper.id ?? null}
            onChip={setChip}
            onSelect={setSelected}
            flags={(r) => withheld.has(r.paper.id) && <span className="verdict hidden">Agent: hidden</span>}
            keys={
              blindAll ? (
                <>
                  <kbd>j</kbd> <kbd>k</kbd> next / previous · <kbd>i</kbd> <kbd>e</kbd> <kbd>u</kbd> decide
                </>
              ) : undefined
            }
          />
          {row && (
            <Screen
              key={row.paper.id}
              slug={slug}
              row={row}
              criteria={facts.criteria}
              editable={editable}
              named={named}
              busy={busy}
              blindAll={blindAll}
              withheld={withheld.has(row.paper.id)}
              onOpen={() => setViewing(row.paper)}
              onMove={move}
              onDecide={(decision, ids, reason, note) =>
                void act(
                  () =>
                    api.decide(slug, person.trim(), [
                      {
                        paper: row.paper.id,
                        decision,
                        criterion: criterionValue(ids),
                        reason,
                        ...(note ? { note } : {}),
                      },
                    ]),
                  blindAll
                    ? `Recorded: ${DECISION_WORDS[decision].toLowerCase()}. The agent's verdict now shows.`
                    : `Recorded: ${DECISION_WORDS[decision].toLowerCase()}.`,
                  // in a blind review the panel stays on the paper, so its revealed verdict shows
                  blindAll ? undefined : () => advance(row.paper.id),
                )
              }
              onAgree={() =>
                void act(
                  () => api.confirm(slug, person.trim(), [row.paper.id]),
                  "Recorded: you agree with the agent.",
                  () => advance(row.paper.id),
                )
              }
            />
          )}
        </div>
      )}
      {current && (
        <ScreeningGuide
          slug={slug}
          person={person}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          criteria={facts.criteria}
          decided={rows.filter((r) => r.person !== null).length}
          revision={revision + reload}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
          stageStatus={status.status}
        />
      )}
      {viewing && (
        <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} person={person} />
      )}
    </div>
  );
}

// ---- progress ---------------------------------------------------------------------------------

function Progress({
  rows,
  facts,
  blindAll,
  onShow,
}: {
  rows: Row[];
  facts: FilterFacts;
  blindAll: boolean;
  onShow: (id: string, chip: Chip) => void;
}) {
  const sample = facts.calibration.sample;
  const labelled = rows.filter((r) => r.inSample && r.person).length;
  const withheld = new Set(blindAll ? facts.hidden : []); // screened, the verdict waiting for the person (H8-4)
  const screened = rows.filter((r) => r.agent || withheld.has(r.paper.id)).length;
  const due = facts.checks_due.length;
  const manual = screened === 0 && rows.length > 0 && rows.every((r) => r.person);
  // a hidden verdict stays out of the totals too, or the counts would give it away
  const counts = { include: 0, exclude: 0, unsure: 0 };
  let waiting = 0;
  for (const r of rows) {
    if (blind(r)) waiting += 1;
    else if (r.final) counts[r.final] += 1;
  }
  const blindWaiting = rows.filter((r) => !r.final && withheld.has(r.paper.id)).length;
  const unscreened = rows.length - waiting - blindWaiting - counts.include - counts.exclude - counts.unsure;
  const { agreement, kappa, n, disagreements } = facts.calibration;
  const steps = [
    {
      title: "Calibrate",
      body: manual ? "Not needed: people screened every paper" : `${labelled} of ${sample.length} labelled by you`,
      done: manual || (sample.length > 0 && labelled === sample.length),
    },
    {
      title: "Agent screens",
      body: manual ? "Not used" : `${screened} of ${rows.length} papers screened`,
      done: manual || (rows.length > 0 && screened === rows.length),
    },
    {
      title: "You check",
      body: due === 0 ? "No checks due" : `${due} ${due === 1 ? "decision needs" : "decisions need"} your check`,
      done: due === 0 && (manual || screened === rows.length) && rows.length > 0,
    },
  ];
  return (
    <section className="screen-progress" aria-label="Screening progress">
      <Steps steps={steps} />
      <div className="screen-totals">
        <span className="tally include">{counts.include} include</span>
        <span className="tally exclude">{counts.exclude} exclude</span>
        <span className="tally unsure">{counts.unsure} unsure</span>
        {waiting > 0 && <span className="tally">{waiting} awaiting your calibration label</span>}
        {blindWaiting > 0 && <span className="tally">{blindWaiting} hidden until you decide</span>}
        {unscreened > 0 && <span className="tally">{unscreened} not screened</span>}
      </div>
      {n > 0 && (
        <div className="calibration" aria-label="Calibration result">
          <p>
            <strong>Calibration:</strong> the agent agreed with you on{" "}
            {agreement === null ? "–" : `${Math.round(agreement * 100)}%`} of {n} {n === 1 ? "paper" : "papers"};{" "}
            {kappa === null ? `Cohen's κ is ${kappaWords(kappa)}.` : `Cohen's κ ${kappa.toFixed(2)}, ${kappaWords(kappa)} agreement.`}
          </p>
          {disagreements.length > 0 && (
            <p className="hint">
              Disagreements:{" "}
              {disagreements.map((d, i) => (
                <span key={d.paper_id}>
                  {i > 0 && ", "}
                  <button type="button" className="link" onClick={() => onShow(d.paper_id, "calibration")}>
                    {rows.find((r) => r.paper.id === d.paper_id)?.paper.title ?? d.paper_id}
                  </button>{" "}
                  (agent {d.agent}, you {d.human})
                </span>
              ))}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

// ---- running and readiness ----------------------------------------------------------------------

function Controls({
  status,
  ready,
  blind,
  sample,
  screened,
  papers,
  named,
  busy,
  running,
  onRun,
  onSubmit,
  onShowCalibration,
}: {
  status: ProjectStatus;
  ready: ReturnType<typeof readiness>;
  /** What blind screening still asks for (a two-reviewer review); none otherwise. */
  blind: string[];
  sample: number;
  screened: number;
  papers: number;
  named: boolean;
  busy: boolean;
  running: boolean;
  onRun: () => void;
  onSubmit: () => void;
  onShowCalibration: () => void;
}) {
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  if (running) return <Working text="The agent is screening the papers against the criteria…" />;
  if (status.status === "awaiting_review") {
    const unlabelled = new Set(ready.unlabelled);
    const toLabel = ready.calibration.filter((p) => unlabelled.has(p)).length;
    const toScreen = ready.calibration.length - toLabel;
    const blockers = [
      toLabel > 0 && `${count(toLabel, "calibration paper")} ${toLabel === 1 ? "needs" : "need"} your label`,
      toScreen > 0 && `${count(toScreen, "calibration paper")} not screened by the agent yet: resume the run`,
      ready.undecided.length > 0 && `${count(ready.undecided.length, "paper")} ${ready.undecided.length === 1 ? "has" : "have"} no decision`,
      ready.due.length > 0 && `${count(ready.due.length, "decision")} ${ready.due.length === 1 ? "needs" : "need"} your check`,
      ...blind,
    ].filter(Boolean) as string[];
    return <Blockers blockers={blockers} ready="Every paper has a decision and every required check is done." />;
  }
  if (status.status === "approved") return null;
  const needLabels = ready.unlabelled.length > 0 && !ready.allByPerson;
  const resume = (status.status === "drafting" || status.status === "failed") && screened > 0; // the server resumes
  return (
    <section className="screen-controls" aria-label="Screening">
      {needLabels ? (
        <p>
          <strong>
            First, label the {ready.unlabelled.length} calibration {ready.unlabelled.length === 1 ? "paper" : "papers"}
          </strong>{" "}
          ({sample - ready.unlabelled.length} of {sample} done). The agent is measured against your own decisions before it
          screens the other papers.{" "}
          <button type="button" className="link" onClick={onShowCalibration}>
            Show them
          </button>
        </p>
      ) : (
        <p>
          {resume
            ? `The agent screened ${screened} of ${papers} papers before it stopped. Resume to screen the rest.`
            : "Your labels are in. The agent now screens every paper against the criteria, with a reason for each."}
        </p>
      )}
      <div className="actions">
        <button type="button" disabled={!named || busy || needLabels || runWait !== null} title={runWait ?? undefined} onClick={onRun}>
          {resume ? "Resume the filter agent" : "Run the filter agent"}
        </button>
        {ready.allByPerson && (
          <button type="button" className="secondary" disabled={!named || busy} onClick={onSubmit}>
            Submit my screening
          </button>
        )}
      </div>
      {!ready.allByPerson && (
        <p className="hint">Or screen every paper yourself: once each one has your decision, you can submit without the agent.</p>
      )}
    </section>
  );
}

// ---- queue ------------------------------------------------------------------------------------

/**
 * The paper table: chips that narrow it, one row per paper with the agent's and the person's
 * decisions. The Full text step (H8-3) shows its reports here too, with its own chips, its own
 * flags beside each title and its own keyboard line.
 */
export function Queue<C extends string = Chip, R extends Row = Row>({
  rows,
  shown,
  chip,
  selected,
  onChip,
  onSelect,
  chips = CHIPS as { id: C; label: string }[],
  match = matches as (row: R, chip: C) => boolean,
  flags,
  keys,
}: {
  rows: R[];
  shown: R[];
  chip: C;
  selected: string | null;
  onChip: (chip: C) => void;
  onSelect: (id: string) => void;
  chips?: { id: C; label: string }[];
  match?: (row: R, chip: C) => boolean;
  /** More flags beside a row's year. */
  flags?: (row: R) => ReactNode;
  /** The keyboard line under the list; the title/abstract keys when not given. */
  keys?: ReactNode;
}) {
  // a queue of thousands of papers draws only the rows near its view (H14-3b); the paper open
  // beside it stays drawn, so j and k and focus always have it
  const { ref: listRef, pieces } = useVisibleRows(shown.length, { rowHeight: 62, keep: shown.findIndex((r) => r.paper.id === selected) });
  return (
    <section className="queue" aria-label="Papers">
      <Chips chips={chips} chosen={chip} count={(id) => rows.filter((r) => match(r, id)).length} onChoose={onChip} />
      {shown.length === 0 ? (
        <p className="quiet queue-empty">{chip === "needs" ? "Nothing waits for you." : "No papers here."}</p>
      ) : (
        <ul className="queue-list" ref={listRef as RefObject<HTMLUListElement>}>
          {pieces.map((piece) => {
            if (!("row" in piece)) return <li key={piece.key} data-spacer="true" aria-hidden="true" style={{ height: piece.room, flex: "none" }} />;
            const r = shown[piece.row];
            return (
              // the papers not drawn still count, for a screen reader: paper N of the whole queue
              <li key={r.paper.id} aria-setsize={shown.length} aria-posinset={piece.row + 1}>
                <button
                  type="button"
                  className={`queue-row${r.paper.id === selected ? " chosen" : ""}`}
                  aria-current={r.paper.id === selected ? "true" : undefined}
                  onClick={() => onSelect(r.paper.id)}
                >
                  <span className="queue-title">{r.paper.title}</span>
                  <span className="queue-meta">
                    {r.paper.year && <span>{r.paper.year}</span>}
                    {r.inSample && <span className="chip">Calibration</span>}
                    {r.due && <span className="chip warn">Check due</span>}
                    {r.disagrees && <span className="chip warn">Disagree</span>}
                    {flags?.(r)}
                  </span>
                  <span className="queue-decisions">
                    {r.agent && (
                      <span className={`verdict ${blind(r) ? "hidden" : r.agent.decision}`} title="The agent's decision">
                        {blind(r) ? "Agent: hidden" : `Agent: ${DECISION_WORDS[r.agent.decision]}`}
                      </span>
                    )}
                    {r.person && (
                      <span className={`verdict ${r.person.decision} mine`} title={`Decided by ${r.person.by}`}>
                        You: {DECISION_WORDS[r.person.decision]}
                      </span>
                    )}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <p className="hint keys">
        {keys ?? (
          <>
            <kbd>j</kbd> <kbd>k</kbd> next / previous · <kbd>i</kbd> <kbd>e</kbd> <kbd>u</kbd> decide · <kbd>a</kbd> agree with the agent
          </>
        )}
      </p>
    </section>
  );
}

// ---- one paper --------------------------------------------------------------------------------

function Screen({
  slug,
  row,
  criteria,
  editable,
  named,
  busy,
  onOpen,
  onMove,
  onDecide,
  onAgree,
  blindAll = false,
  withheld = false,
}: {
  slug: string;
  row: Row;
  criteria: Criterion[];
  editable: boolean;
  named: boolean;
  busy: boolean;
  /** A two-reviewer review: the person decides blind, so there is no one-click agreement (H8-4). */
  blindAll?: boolean;
  /** The server withholds the agent's verdict on this paper until the person decides. */
  withheld?: boolean;
  onOpen: () => void;
  onMove: (step: number) => void;
  onDecide: (decision: DecisionValue, ids: string[], reason: string, note: string) => void;
  onAgree: () => void;
}) {
  // the paper's full record (its abstract); the title and year from the list show until it
  // arrives, and a failure only means the abstract is missing
  const details = useLoad(`paper:${slug}:${row.paper.id}`, () => api.paper(slug, row.paper.id)).data;
  const [revealed, setRevealed] = useState(false);
  const [changing, setChanging] = useState(false);
  const [decision, setDecision] = useState<DecisionValue | null>(null);
  const [ids, setIds] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const [note, setNote] = useState(row.person?.note ?? "");
  const reasonField = useRef<HTMLTextAreaElement>(null);
  const hidden = blind(row) && !revealed;
  const deciding = editable && (row.person === null || changing);
  // a paper the agent could not screen (criterion "unscreened", H7-1) has nothing to agree with
  const canAgree =
    editable && !blindAll && row.agent !== null && row.agent.criterion !== "unscreened" && !hidden && row.person === null;

  const text = (id: string) => criteria.find((c) => c.id === id)?.text ?? null;

  /** Tick exactly `next`; the Reason box gains or loses each criterion's line with it (#301). */
  function pick(next: string[]) {
    setReason((now) => withCriteria(now, ids, next, text));
    setIds(next);
  }

  function choose(value: DecisionValue) {
    setDecision(value);
    const agentMet = (row.agent?.checks ?? []).filter((c) => c.verdict === "met").map((c) => c.id);
    const exclusion = new Set(criteria.filter((c) => c.kind === "exclusion").map((c) => c.id));
    if (value === "include") pick(criteria.filter((c) => c.kind === "inclusion").map((c) => c.id));
    else if (value === "exclude") pick(hidden ? [] : agentMet.filter((id) => exclusion.has(id)));
    else pick([]);
    reasonField.current?.focus();
  }

  // keyboard: j/k move, i/e/u decide, a agree; never while typing in a field
  const keys = useRef({ choose, onMove, onAgree, canAgree, deciding });
  useEffect(() => {
    keys.current = { choose, onMove, onAgree, canAgree, deciding };
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (typing(event)) return;
      if (document.querySelector(".viewer")) return; // the paper viewer has the keyboard
      const k = keys.current;
      const key = event.key.toLowerCase();
      if (key === "j") k.onMove(1);
      else if (key === "k") k.onMove(-1);
      else if (key === "a" && k.canAgree) k.onAgree();
      else if (k.deciding && (key === "i" || key === "e" || key === "u")) {
        event.preventDefault(); // the letter must not land in the reason field focused next
        k.choose(key === "i" ? "include" : key === "e" ? "exclude" : "unsure");
      } else return;
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const paper = details ?? row.paper;
  const excludes = (id: string) => criteria.find((c) => c.id === id)?.kind === "exclusion";
  const tooLong = reasonLength(reason) > MAX_REASON; // the ticked criteria alone can pass the limit
  const canSave = named && !busy && decision !== null && reason.trim() !== "" && !tooLong;

  return (
    <section className="screen-panel" aria-label={`Screening ${paper.title}`}>
      <header className="screen-head">
        <div>
          <h2>{paper.title}</h2>
          <p className="hint">
            {[
              paper.authors && paper.authors.length > 0
                ? paper.authors.slice(0, 3).join(", ") + (paper.authors.length > 3 ? " et al." : "")
                : null,
              paper.year,
              paper.venue,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        <button type="button" className="secondary small" onClick={onOpen}>
          Open paper
        </button>
      </header>
      {(row.inSample || row.inCheck || row.due || row.disagrees) && (
        <p className="screen-flags">
          {row.inSample && <span className="chip">Calibration paper</span>}
          {row.inCheck && <span className="chip">Blind check paper</span>}
          {row.due && <span className="chip warn">The review type asks you to check this decision</span>}
          {row.disagrees && <span className="chip warn">You and the agent disagree</span>}
        </p>
      )}
      <details className="abstract" open>
        <summary>Abstract</summary>
        <p>{details === null ? "Loading…" : paper.abstract || "No abstract in the record. Open the paper to read it."}</p>
      </details>

      <section className="agent-verdict" aria-label="The agent's screening">
        <h3>The agent</h3>
        {row.agent === null && withheld ? (
          <HiddenVerdict />
        ) : row.agent === null ? (
          <p className="quiet">The agent has not screened this paper yet.</p>
        ) : hidden ? (
          <div className="blind">
            <p>
              Hidden until you decide. This is a calibration paper: your own decision is what the agent is measured
              against.
            </p>
            <button type="button" className="secondary small" onClick={() => setRevealed(true)}>
              Show the agent's verdict
            </button>
          </div>
        ) : (
          <>
            <p className="verdict-line">
              <span className={`verdict ${row.agent.decision}`}>{DECISION_WORDS[row.agent.decision]}</span>
              <span className="hint">{Math.round(row.agent.confidence * 100)}% confident</span>
            </p>
            <p>{row.agent.reason}</p>
            {row.agent.checks.length > 0 && (
              <table className="checklist">
                <thead>
                  <tr>
                    <th scope="col">Criterion</th>
                    <th scope="col">Verdict</th>
                    <th scope="col">Why</th>
                  </tr>
                </thead>
                <tbody>
                  {row.agent.checks.map((c) => (
                    <tr key={c.id}>
                      <th scope="row">
                        <span className="crit-id">{c.id}</span> {text(c.id)}
                        <span className="hint">{excludes(c.id) ? " Exclusion: met excludes." : ""}</span>
                      </th>
                      <td>
                        <span className={`check ${c.verdict}${excludes(c.id) ? " excl" : ""}`}>{VERDICT_WORDS[c.verdict]}</span>
                      </td>
                      <td>{c.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}
      </section>

      <section className="my-decision" aria-label="Your decision">
        <h3>Your decision</h3>
        {row.person && !changing && (
          <div className="decided">
            <p className="verdict-line">
              <span className={`verdict ${row.person.decision} mine`}>{DECISION_WORDS[row.person.decision]}</span>
              <span className="hint">
                {isConfirmation(row.person) ? "agreed with the agent" : criterionIds(row.person.criterion).join(", ") || "no criterion named"} · by{" "}
                {row.person.by}
              </span>
            </p>
            {!isConfirmation(row.person) && <p>{row.person.reason}</p>}
            {row.person.note && (
              <p className="person-note">
                <span className="hint">Your note:</span> {row.person.note}
              </p>
            )}
            {editable && (
              <button type="button" className="secondary small" onClick={() => setChanging(true)}>
                Change
              </button>
            )}
          </div>
        )}
        {!editable && row.person === null && <p className="quiet">No decision by a person.</p>}
        {deciding && (
          <form
            className="decide-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (canSave && decision) onDecide(decision, ids, reason.trim(), note.trim());
            }}
          >
            <div className="segmented" role="radiogroup" aria-label="Decision">
              {(["include", "exclude", "unsure"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={decision === value}
                  className={`seg ${value}${decision === value ? " chosen" : ""}`}
                  onClick={() => choose(value)}
                >
                  {DECISION_WORDS[value]} <kbd aria-hidden="true">{value[0]}</kbd>
                </button>
              ))}
            </div>
            {decision !== null && criteria.length > 0 && (
              <fieldset className="criteria-pick">
                <legend>{decision === "exclude" ? "Excluded because of" : "Rests on"}</legend>
                {criteria.map((c) => (
                  <label key={c.id}>
                    <input
                      type="checkbox"
                      checked={ids.includes(c.id)}
                      onChange={(e) => pick(e.target.checked ? [...ids, c.id] : ids.filter((x) => x !== c.id))}
                    />
                    <span className="crit-id">{c.id}</span> {c.text}
                  </label>
                ))}
              </fieldset>
            )}
            <label className="reason-field">
              Reason
              <textarea
                ref={reasonField}
                aria-label="Reason"
                rows={2}
                value={reason}
                placeholder="Why, in a sentence. It is kept with the decision for the audit trail."
                onChange={(e) => setReason(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && canSave && decision)
                    onDecide(decision, ids, reason.trim(), note.trim());
                }}
              />
            </label>
            <label className="reason-field">
              Your note (optional)
              <textarea
                aria-label="Your note"
                rows={2}
                maxLength={MAX_NOTE}
                value={note}
                placeholder="Your own thinking on this paper: what tipped it, a pattern you follow. The screening guide learns from it."
                onChange={(e) => setNote(e.target.value)}
              />
            </label>
            {tooLong && (
              <p className="error">
                The reason is {reasonLength(reason)} characters; the limit is {MAX_REASON}. Shorten it or untick a criterion.
              </p>
            )}
            <div className="actions">
              <button type="submit" disabled={!canSave}>
                Save decision
              </button>
              {canAgree && (
                <button type="button" className="secondary" disabled={!named || busy} onClick={onAgree}>
                  Agree with the agent <kbd aria-hidden="true">a</kbd>
                </button>
              )}
              {changing && (
                <button type="button" className="secondary" onClick={() => setChanging(false)}>
                  Cancel
                </button>
              )}
            </div>
            {!named && <p className="hint">{cannot("record decisions")}</p>}
          </form>
        )}
      </section>
    </section>
  );
}
