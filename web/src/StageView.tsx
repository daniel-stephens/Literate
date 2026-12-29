// Screen 1 (SPEC §3.9): where the project is, its current draft, and the person's decisions.
// Approve and Send back exist only while the checkpoint awaits review, and always carry the
// person's id; the API (and behind it the stage machine) still decides.
import "./StageView.css";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { CanWrite, Held, Refused, RunHeld, type Role, READ_ONLY } from "./access";
import { useRunHeld } from "./data/useRunHeld";
import AmendProtocol from "./features/scoping/AmendProtocol";
import { api, ApiError, type Draft, type ProjectStatus } from "./api";
import { runningNote } from "./runningJob";
import { useJob } from "./useJob";
import { useProjectBursts } from "./events";
import { useLoadOrder } from "./data/useLoadOrder";
import DatabaseConnection from "./features/project/DatabaseConnection";
import Tabs, { panelId, TabPanel, tabId } from "./components/Tabs";
import CriteriaTrial from "./features/scoping/CriteriaTrial";
import DirectionCards from "./features/scoping/DirectionCards";
import StageProgress from "./StageProgress";
import { DecisionSlot } from "./Workbench";
import { linkProps } from "./routes";
import Understanding from "./features/scoping/Understanding";
import type { QueryEdits } from "./features/gather/GatherPage";
import { onDemand } from "./components/onDemand";
import type { PaperOnScreen } from "./reviewView";
import GoBack from "./GoBack";
import LlmConnection, { LlmPill } from "./features/project/LlmConnection";
import Members from "./features/project/Members";
import PaperUpload from "./PaperUpload";
import ProjectConfig from "./features/project/ProjectConfig";
import ProtocolDocument from "./features/scoping/ProtocolDocument";
import ProtocolForm from "./features/scoping/ProtocolForm";
import { emptyProtocol, fromDraft, type ProtocolData } from "./features/scoping/protocolEdits";
import {
  approveLabel,
  STAGES,
  aboutStage,
  nextStep,
  positionIn,
  searchOn,
  stageIndex,
  stagesFor,
  stepLabel,
  placeLabel,
  spentLabel,
  stageLabel,
  stageOf,
  stageTitle,
  type NextStep,
} from "./stages";

// Each stage's page is loaded the first time it is looked at (H14-3a): the Project and Scoping
// pages, where a review starts, come with the app.
const GatherPage = onDemand(() => import("./features/gather/GatherPage"));
const FilterSteps = onDemand(async () => ({ default: (await import("./features/filter/FulltextPage")).FilterSteps }));
const ReviewPage = onDemand(() => import("./features/review/ReviewPage"));
const AppraisalPage = onDemand(() => import("./features/appraisal/AppraisalPage"));
const SynthesisPage = onDemand(() => import("./features/synthesis/SynthesisPage"));
const ReportsPanel = onDemand(() => import("./features/synthesis/ReportsPanel"));

/** Scoping statuses at which the person may write the protocol without the agent (H1-12a). */
const WRITABLE = ["not_started", "sent_back", "failed"] as const;

/** The open protocol form: where it starts, and whether it writes a protocol or edits a draft. */
interface Editing {
  start: ProtocolData;
  text?: string;
  asText: boolean;
  writing: boolean;
  /** The draft version the form opened from; another save (a tab, the CLI) moves ``draft.version``. */
  version: number | null;
}

/** Open the form on the latest draft (when there is one), else on a blank protocol. */
function openForm(draft: Draft | null, writing: boolean): Editing {
  const parsed = fromDraft(draft?.protocol);
  const text = draft?.version != null && typeof draft.text === "string" ? draft.text : undefined;
  return {
    start: parsed ?? emptyProtocol(),
    text,
    asText: parsed === null && text !== undefined,
    writing,
    version: draft?.version ?? null,
  };
}

interface Props {
  slug: string;
  person: string;
  /** The stage the person is looking at (null follows the current one); kept here if not given. */
  view?: string | null;
  onView?: (stage: string) => void;
  /** Called when `view` is a stage this review's type does not use (an address can name any
   * stage); the caller shows the review where it is instead. */
  onStray?: () => void;
  /** Told the caller's role in the project once it is known (H12-2b). */
  onRole?: (role: Role | undefined) => void;
  /** Told the paper on show in the Review workspace, null when none is (H5-12). */
  onPaper?: (paper: PaperOnScreen | null) => void;
}

/** How many model changes the warning lists: a provider moving a name step by step can flip
 * between two models many times (H13-12). */
const MODEL_CHANGES_SHOWN = 3;

export default function StageView({ slug, person, view: shownView, onView, onStray, onRole, onPaper }: Props) {
  const [status, setStatus] = useState<ProjectStatus | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  // why a run failed that left the stage where it was (exploring directions): nothing else says it,
  // so no load clears it, only the person's next action or a later run, also from the chat (#953)
  const [runFailure, setRunFailure] = useState<{ text: string; jobId: string } | null>(null);
  // a refused approval of a screening step, which its Disagreements panel explains (H8-4)
  const [refusal, setRefusal] = useState<{ checkpoint: string; message: string } | null>(null);
  // What an action just did ("Approved. Scoping is next."). Each notice has an identity (`seq`), so
  // the same words said twice are two notices, and remembers the number of the latest load of the
  // status started when it was said (`from`): only a load started after it can judge it (#887).
  const [said, setSaid] = useState<{ text: string; seq: number; from: number } | null>(null);
  const notice = said?.text ?? null;
  // the loads of the status, numbered as they start (#887), and the number of the one shown
  const statusLoads = useLoadOrder();
  const adoptedLoads = useLoadOrder();
  const pastLoads = useLoadOrder();
  const [shownLoad, setShownLoad] = useState(0);
  const errorThrough = useRef(0); // the last load that leaves an action's refusal on screen (#953)
  const counts = useRef({ seq: 0 });
  // Where the notice's action took the review ("checkpoint status"): given by the action's own
  // answer where it has one (approve, send back, approve the queries), else read from the first
  // load of the status that started after the notice was said (#793, #887).
  const [arrived, setArrived] = useState<{ seq: number; place: string } | null>(null);
  const setNotice = useCallback((text: string | null, to?: { checkpoint: string; status: string }) => {
    if (text === null) return setSaid(null);
    counts.current.seq += 1;
    setSaid({ text, seq: counts.current.seq, from: statusLoads.started() });
    setArrived(to ? { seq: counts.current.seq, place: `${to.checkpoint} ${to.status}` } : null);
  }, [statusLoads]);
  // edits of the query plan are open on the Gather page and not saved (#243)
  const [unsavedQueries, setUnsavedQueries] = useState<QueryEdits>(false);
  const [reviewUnsaved, setReviewUnsaved] = useState(false); // unsaved work on the Review page (#316)
  const [note, setNote] = useState("");
  const [decisionSlot, setDecisionSlot] = useState<HTMLElement | null>(null); // where a page says what is left
  const [editing, setEditing] = useState<Editing | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0); // bump to reload after an action
  const [ownView, setOwnView] = useState<string | null>(null);
  const [showMembers, setShowMembers] = useState(false);
  const [scopingTab, setScopingTab] = useState("protocol"); // Protocol, Directions or Sources
  /** Open the protocol form, and show the tab it is under, so it never opens out of sight. */
  const openEditing = (form: Editing) => {
    setEditing(form);
    setScopingTab("protocol");
  };
  const view = onView ? (shownView ?? null) : ownView;
  const setView = onView ?? setOwnView;

  // anything recorded by the agent, the CLI or another tab reloads the view: once per burst, as a
  // run records several events at once (H14-3c); a person's own action reloads at once by itself
  useProjectBursts(slug, () => setRevision((n) => n + 1));

  useEffect(() => {
    // a load that completes is shown unless a later one has been (useLoadOrder): a newer load
    // starting does not drop it, so a run's events cannot keep the page on an old status (#887)
    const { seq, take } = statusLoads.start(slug);
    api
      .status(slug)
      .then(async (loaded) => {
        // a finished review has no checkpoint to show (the API refuses "done")
        const shown = loaded.checkpoint === "done" ? null : await api.draft(slug, loaded.checkpoint);
        if (!take()) return;
        setStatus(loaded);
        setShownLoad(seq);
        setDraft(shown);
        // a load that works clears a load that failed, but not the refusal it was made to check
        if (seq > errorThrough.current) setError(null);
        // nothing left to edit or write: the draft left review, an agent took over, scoping is over
        setEditing((open) => {
          if (open === null || loaded.checkpoint !== "scoping") return null;
          const still = open.writing
            ? (WRITABLE as readonly string[]).includes(loaded.status)
            : loaded.status === "awaiting_review";
          return still ? open : null;
        });
      })
      .catch((err: Error) => {
        if (take()) setError(err.message);
      });
  }, [slug, revision, statusLoads]);

  // The server refuses writes until the running job has ended, which is after its draft shows and
  // just after its last event: follow the job itself, then read the status again (#953).
  // Its end is kept, so a status read that then fails does not leave the buttons off.
  const [ended, setEnded] = useState<string | null>(null);
  const job = status?.job && status.job.job_id !== ended ? status.job : null;
  const jobId = job?.job_id ?? null;
  if (runFailure !== null && jobId !== null && jobId !== runFailure.jobId) setRunFailure(null);
  useJob(
    slug,
    jobId,
    () => {
      setEnded(jobId);
      setRevision((n) => n + 1);
    },
    true,
  );
  // after a 409 the review is not as this page has it (a job runs, it moved on): read it again,
  // and leave the reason on screen through that read
  const recheck = useCallback(
    (err: unknown) => {
      if (!(err instanceof ApiError) || err.status !== 409) return;
      errorThrough.current = statusLoads.started() + 1;
      setRevision((n) => n + 1);
    },
    [statusLoads],
  );

  const role = status?.role;
  const runHeld = useRunHeld(slug, role);
  useEffect(() => onRole?.(role), [role, onRole]);

  // an address may name any stage: one this review's type does not use goes back to where the review is
  const stray =
    status !== null && view !== null && view !== "done" && !stagesFor(status.checkpoints).some((s) => s.id === view);
  // the stage last turned away, for the note; it goes when the person chooses a stage
  const [strayed, setStrayed] = useState<string | null>(null);
  if (stray && view !== strayed) setStrayed(view);
  else if (!stray && view !== null && strayed !== null) setStrayed(null);
  useEffect(() => {
    if (stray) onStray?.();
  }, [stray, onStray]);

  // a finished stage that has a document (the settings, the approved protocol) can be read again
  const pastStage =
    status !== null && view !== null && PAST_DOCS.has(view) && view !== stageOf(status.checkpoint) ? view : null;
  const [past, setPast] = useState<{ stage: string; draft: Draft } | null>(null);
  // the adopted protocol, kept once read so an open Amend form survives a look at another stage
  const [adopted, setAdopted] = useState<Draft | null>(null);
  // the last re-read of it failed: the Amend form says the version could not be checked (#324)
  const [adoptedUnchecked, setAdoptedUnchecked] = useState(false);
  const keepsAdopted = adopted !== null;
  // while Scoping itself is shown past its checkpoint, the effect below reads the same draft
  const scopingShown = pastStage === "scoping";
  useEffect(() => {
    // re-read it on every recorded event, on any stage: an amendment made elsewhere while the form
    // was hidden must show as stale the moment the person comes back, not after a reload
    // a newer read does not drop this one (#890): another project, or no copy to keep, does
    const wanted = keepsAdopted && !scopingShown;
    const { take } = adoptedLoads.start(`${slug}\n${wanted}`);
    if (!wanted) return;
    api
      .draft(slug, "scoping")
      .then((loaded) => {
        if (!take()) return;
        setAdopted(loaded);
        setAdoptedUnchecked(false);
      })
      .catch(() => {
        if (take()) setAdoptedUnchecked(true); // the copy held stays, said to be unchecked
      });
  }, [slug, keepsAdopted, scopingShown, revision, adoptedLoads]);
  useEffect(() => {
    // a newer read does not drop this one (#890): another project or stage, or none, does
    const { take } = pastLoads.start(`${slug}\n${pastStage}`);
    if (pastStage === null) return;
    api
      .draft(slug, pastStage)
      .then((loaded) => {
        if (!take()) return;
        setPast({ stage: pastStage, draft: loaded });
        if (pastStage === "scoping") {
          setAdopted(loaded);
          setAdoptedUnchecked(false);
        }
      })
      .catch(() => {
        // the note above still says what the stage was; for Scoping, the Amend form says too
        if (take() && pastStage === "scoping") setAdoptedUnchecked(true);
      });
  }, [slug, pastStage, revision, pastLoads]);

  const saidSeq = said?.seq ?? null;
  useEffect(() => {
    if (saidSeq === null) return;
    const timer = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(timer);
  }, [saidSeq, setNotice]);

  // A notice belongs to the place (checkpoint and status) its action took the review to: the one
  // its answer gave, or else the place shown by the first load of the status that started after
  // it was said, which is the same place when the action moved nothing. Once a load after the
  // notice shows another place, it is out of date and goes, without waiting for the timer above:
  // the agent starts drafting, the searches finish and the review is back where it was, another
  // stage begins, or the review moved again before the page had loaded at all.
  const place = status === null ? null : `${status.checkpoint} ${status.status}`;
  if (said !== null && place !== null && shownLoad > said.from) {
    if (arrived?.seq !== said.seq) setArrived({ seq: said.seq, place });
    else if (place !== arrived.place) setSaid(null);
  }

  async function act<T>(action: () => Promise<T>, after?: (result: T) => void, failed?: (message: string) => void) {
    setBusy(true);
    setRunFailure(null);
    try {
      const result = await action();
      after?.(result);
      setError(null);
      setRefusal(null);
      setRevision((n) => n + 1);
    } catch (err) {
      setError((err as Error).message); // the API's own message
      failed?.((err as Error).message);
      recheck(err);
    } finally {
      setBusy(false);
    }
  }

  if (status === null) {
    // in the same shell as the loaded page, so the rail is not remounted once it loads
    return (
      <Shell canWrite held={null} runHeld={null} refused={recheck}>
        <div className="stage">
          <div className="facts" aria-hidden="true" />
          <StageRail checkpoint="" viewing="" onSelect={() => {}} />
          <div className="stage-column">
            <div className="stage-scroll stage-loading">
              {error ? (
                <p className="error" role="alert">
                  {error}
                </p>
              ) : (
                <div className="skeleton" aria-label="Loading">
                  <span />
                  <span />
                  <span />
                </div>
              )}
            </div>
          </div>
        </div>
      </Shell>
    );
  }
  const awaiting = status.status === "awaiting_review";
  // a read-only member reads everything but is offered no write (H12-2b); the server refuses them too
  const readOnly = status.role === "read-only";
  const named = person.trim() !== "" && !readOnly;
  const working = job === null ? null : runningNote(job); // why every write waits
  const canDecide = awaiting && named && !busy && working === null;
  const checkpoint = status.checkpoint;
  // an approval would close the Review page's open answer unsaved, for good (#316)
  const reviewHeld = checkpoint === "review" && reviewUnsaved;
  // before any draft, or after a send back or a failure, the person may write the protocol (H1-12a)
  const canWrite = checkpoint === "scoping" && (WRITABLE as readonly string[]).includes(status.status);
  const currentStage = stageOf(checkpoint);
  // "done" before the review is complete (asked for by the last approval, before the status
  // reloads, or typed into the address) is the stage the review is at
  const viewing = (stray || (view === "done" && checkpoint !== "done") ? null : view) ?? currentStage;
  const showingCurrent = viewing === currentStage;
  // Directions and Sources exist only while scoping is the stage in hand: then its parts are tabs
  const tabbed = viewing === "scoping" && currentStage === "scoping";
  // the draft moved on (another tab, the CLI) while the Edit form was open: saving would drop that version
  const editStale =
    editing !== null && !editing.writing && draft?.version != null && editing.version !== draft.version;
  const step = nextStep(status);
  // a drafted protocol waiting for the person's check: the state the Ink mock-up was signed off in
  const checking = tabbed && showingCurrent && awaiting && checkpoint === "scoping";
  // gather.search is reviewed twice: first its queries (approve-queries), then their results
  const queriesPending =
    checkpoint === "gather.search" && awaiting && draft?.checkpoint === checkpoint && !draft.queries_approved_by;

  // the stages where the work comes first (#964): the title and the progress are one line, and the
  // decision bar says what is left
  const workFirst = WORK_FIRST.has(viewing);
  const progress = (
    <StageProgress slug={slug} stage={viewing} checkpoint={checkpoint} checkpoints={status.checkpoints} revision={revision} />
  );
  const page = (
    <div className="stage">
      {/* the line of facts: a band under the header, on every stage (H14-1c1) */}
      <div className="facts" role="group" aria-label="About this review">
        <span className={`pill ${awaiting ? "you" : status.status}`} data-testid="position" title={`${checkpoint} · ${status.status}`}>
          {placeLabel(checkpoint, status.status, status.checkpoints)}
        </span>
        {status.protocol_version >= 1 ? (
          <a {...linkProps({ name: "protocol", slug })} title="The protocol's versions and what was done under each">
            protocol v{status.protocol_version}
          </a>
        ) : (
          <span>protocol v{status.protocol_version}</span>
        )}
        <span>
          {status.papers} {status.papers === 1 ? "paper" : "papers"}
        </span>
        <span title="Spent on agent calls so far">{spentLabel(status.spent_usd)}</span>
        <LlmPill slug={slug} onOpen={() => setView("project")} />
        <button
          type="button"
          className="link"
          aria-expanded={showMembers}
          aria-controls={showMembers ? "members-panel" : undefined}
          onClick={() => setShowMembers((open) => !open)}
        >
          Members{readOnly ? " (you can read only)" : ""}
        </button>
      </div>
      <StageRail
        checkpoint={checkpoint}
        checkpoints={status.checkpoints}
        viewing={viewing}
        onSelect={setView}
      />
      <div className="stage-column">
        <header className={workFirst ? "stage-head one-line" : "stage-head"}>
          <div>
            {/* what it is an attempt of is in the header, by name (#634) */}
            {!workFirst && <p className="eyebrow">{status.name}</p>}
            <h1>{stageTitle(viewing)}</h1>
          </div>
          {workFirst && progress}
        </header>
        <div className="stage-scroll">
          {!workFirst && progress}
          {showMembers && <Members slug={slug} onChanged={() => setRevision((n) => n + 1)} />}
          {readOnly && (
            <p className="notice read-only-note">
              Your role in this review is read-only: you can read everything, but not approve, run, upload or change
              anything. A project owner can change your role.
            </p>
          )}
          {runHeld !== null && (
            <p className="notice run-held" role="status">
              {runHeld}
            </p>
          )}
          {strayed !== null && (
            <p className="notice" role="status">
              This review has no {stageLabel(strayed)} stage. Showing where the review is.
            </p>
          )}
          {notice && (
            <p className="notice" role="status">
              {notice}
            </p>
          )}
          {/* with the protocol form open the error shows by its Save button, which may be far below */}
          {/* the open protocol form shows the error beside its Save; under another tab the form is
              out of sight, so the page says it */}
          {error && !(editing !== null && showingCurrent && (!tabbed || scopingTab === "protocol")) && (
            <p className="error" role="alert">
              {error}
            </p>
          )}

          {runFailure && (
            <p className="error" role="alert">
              {runFailure.text}
            </p>
          )}

          {viewing === "project" && (
            <div className="connections">
              <LlmConnection slug={slug} person={person} role={status.role} />
              {searchOn(status) && <DatabaseConnection slug={slug} person={person} />}
            </div>
          )}

          {checking ? (
            <CheckTheDraft what={step.body} />
          ) : showingCurrent ? (
            // with something to check, the work itself and the decision bar say what to do
            !(workFirst && awaiting) && <NextStepNote step={step} />
          ) : (
            <AboutNote {...aboutStage(viewing, checkpoint, searchOn(status))} />
          )}

          {!showingCurrent && viewing !== "gather" && stageIndex(viewing) < stageIndex(checkpoint) && (
            <GoBack
              slug={slug}
              person={person}
              to={viewing}
              label={stageLabel(viewing)}
              onDone={(message) => {
                setNotice(message);
                setRevision((n) => n + 1);
              }}
            />
          )}

          {(status.model_changes ?? []).length > 0 && (
            // on every stage: work on either side of the change is from different models (H13-12)
            <section className="notes" aria-label="Model change">
              <h2>The model changed during this review</h2>
              <ul>
                {(status.model_changes ?? []).slice(-MODEL_CHANGES_SHOWN).map((change, i) => (
                  <li key={i}>{change.message.replaceAll("`", "")}</li>
                ))}
              </ul>
              <p>
                {(status.model_changes ?? []).length > MODEL_CHANGES_SHOWN
                  ? `These are the latest of ${(status.model_changes ?? []).length} changes. `
                  : ""}
                The Methods download (methods.md) records {(status.model_changes ?? []).length === 1 ? "it" : "them all"}.
              </p>
            </section>
          )}

          {showingCurrent && status.send_back_notes.length > 0 && (
            <section className="notes">
              <h2>Your notes to the agent</h2>
              <ul>
                {status.send_back_notes.map((n, i) => (
                  <li key={i}>{n}</li>
                ))}
              </ul>
            </section>
          )}

          {viewing === "gather" ? (
            <GatherPage
              slug={slug}
              person={person}
              status={status}
              draft={showingCurrent ? draft : null}
              onChanged={() => setRevision((n) => n + 1)}
              onConfigure={() => setView("project")}
              onOpenStage={setView}
              onUnsavedQueries={setUnsavedQueries}
              onWentBack={(message) => {
                setNotice(message);
                setRevision((n) => n + 1);
              }}
            />
          ) : null}

          {viewing === "filter" && stageIndex(checkpoint) >= stageIndex("filter") && (
            <FilterSteps
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => {
                setRevision((n) => n + 1);
                setRefusal(null); // what was refused may be settled now; approving again tells
              }}
              refusal={refusal}
            />
          )}

          {/* kept mounted, hidden, while an answer or a note is typed and not saved: choosing another
              stage and coming back keeps the work (#316). A plain wrapper, as for the protocol forms
              below: it is the column's child that index.css centres. */}
          {(viewing === "review" || reviewUnsaved) && stageIndex(checkpoint) >= stageIndex("review") && (
            <div hidden={viewing !== "review"}>
              <ReviewPage
                slug={slug}
                person={person}
                status={status}
                revision={revision}
                onChanged={() => setRevision((n) => n + 1)}
                active={viewing === "review"}
                onUnsaved={setReviewUnsaved}
                onPaper={onPaper}
              />
            </div>
          )}

          {viewing === "appraisal" && stageIndex(checkpoint) >= stageIndex("appraisal") && (
            <AppraisalPage
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => setRevision((n) => n + 1)}
            />
          )}

          {/* once the review is complete the downloads are what the person came for: they go first */}
          {viewing === "done" && <ReportsPanel slug={slug} revision={revision} />}

          {/* after sign-off the done view keeps the signed-off report (and its downloads, above) */}
          {(viewing === "synthesis" || viewing === "done") && stageIndex(checkpoint) >= stageIndex("synthesis") && (
            <SynthesisPage
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => setRevision((n) => n + 1)}
            />
          )}

          {viewing === "synthesis" && <ReportsPanel slug={slug} revision={revision} />}

          {/* with a draft to decide on, the dock says it; while drafting, the next step does */}
          {tabbed && working && !awaiting && status.status !== "drafting" && (
            <p className="hint" role="status">
              {working} You can go on once it has finished.
            </p>
          )}

          {/* Scoping's parts are tabs while it is the stage in hand (H14-1d). The panels stay
              mounted, so a form left open in one is there on return. */}
          {tabbed && (
            <Tabs
              label="Scoping"
              prefix="scoping"
              tabs={[
                { id: "protocol", label: "Protocol" },
                { id: "directions", label: "Directions" },
                { id: "sources", label: "Sources", count: status.papers },
              ]}
              selected={scopingTab}
              onSelect={setScopingTab}
            />
          )}

          <Part tabbed={tabbed} id="protocol" selected={scopingTab}>
            {/* kept mounted while scoping is the stage in hand, hidden on another stage: a line half
                typed in the outline is there on return */}
            {currentStage === "scoping" && draft?.version == null && status.status !== "drafting" && (
              <div hidden={viewing !== "scoping"}>
                <Understanding slug={slug} revision={revision} person={person} />
              </div>
            )}

            {/* kept mounted once read, hidden on another stage: leaving and coming back keeps an open amendment */}
            {adopted !== null &&
              typeof adopted.text === "string" &&
              stageIndex(checkpoint) > STAGES.findIndex((s) => s.id === "scoping") && (
                <div hidden={viewing !== "scoping"}>
                  <AmendProtocol
                    slug={slug}
                    person={person}
                    text={adopted.text}
                    protocol={adopted.protocol}
                    version={adopted.version}
                    checkFailed={adoptedUnchecked}
                    onRefused={() => setRevision((n) => n + 1)}
                    revision={revision}
                    onDone={(message) => {
                      setNotice(message);
                      setRevision((n) => n + 1);
                    }}
                  />
                </div>
              )}

            {OWN_PAGES.has(viewing) ? null : showingCurrent ? (
              currentStage === "scoping" && status.status === "drafting" ? (
                <div className="skeleton tall" aria-hidden="true">
                  <span />
                  <span />
                  <span />
                  <span />
                </div>
              ) : (
                <DraftPanel
                  draft={draft}
                  actions={
                    checking && editing === null ? (
                      <button type="button" className="secondary small" disabled={!canDecide} onClick={() => openEditing(openForm(draft, false))}>
                        Edit protocol
                      </button>
                    ) : undefined
                  }
                  onAddSuggestion={
                    checkpoint === "scoping" && canDecide && editing === null // the open form's save would drop it
                      ? (id) =>
                          void act(
                            () => api.acceptSuggestion(slug, id, person.trim()),
                            (saved) => setNotice(`Added. Saved as protocol v${saved.protocol_version}.`),
                          )
                      : undefined
                  }
                />
              )
            ) : past !== null && past.stage === viewing && stageIndex(checkpoint) > STAGES.findIndex((s) => s.id === viewing) ? (
              <DraftPanel draft={past.draft} />
            ) : null}

            {viewing === "scoping" && checkpoint === "scoping" && awaiting && draft?.version != null && (
              <CriteriaTrial
                slug={slug}
                papers={status.papers}
                version={draft.version}
                criteria={(() => {
                  const parsed = fromDraft(draft.protocol);
                  return parsed ? [...parsed.inclusion, ...parsed.exclusion] : [];
                })()}
                revision={revision}
              />
            )}

            {showingCurrent && canWrite && editing === null && (
              <section className="write-own" aria-label="Write the protocol yourself">
                <p>
                  {status.status === "not_started"
                    ? "Know your questions and criteria already? Write the protocol yourself instead of drafting it with the agent."
                    : "You can also write the protocol yourself, starting from the last draft."}
                </p>
                <button
                  type="button"
                  className="secondary"
                  disabled={!named || busy || working !== null}
                  title={named ? (working ?? undefined) : READ_ONLY}
                  onClick={() => openEditing(openForm(draft, true))}
                >
                  Write the protocol yourself
                </button>
              </section>
            )}

            {/* kept mounted while open, hidden on another stage: leaving and coming back keeps the work */}
            {editing !== null && (
              <div hidden={!showingCurrent}>
              <ProtocolForm
                key={`${editing.writing ? "write" : "edit"}-${editing.version ?? "new"}`}
                initial={editing.start}
                initialText={editing.text}
                startAsText={editing.asText}
                title={editing.writing ? "Write the protocol" : "Edit the protocol"}
                saveLabel={editing.writing ? "Save for review" : "Save as new version"}
                disabled={!named || busy || working !== null || editStale || !(editing.writing ? canWrite : awaiting)}
                needsChange={!editing.writing}
                onSave={(text) =>
                  void act(
                    () => api.editProtocol(slug, person.trim(), text),
                    (saved) => {
                      setEditing(null);
                      setNotice(
                        editing.writing
                          ? `Saved as protocol v${saved.protocol_version}. Check it, then approve it below.`
                          : `Saved as protocol v${saved.protocol_version}.`,
                      );
                    },
                  )
                }
                onCancel={() => setEditing(null)}
              >
                {editStale && (
                  <p className="error" role="alert">
                    The draft was saved as v{draft?.version} while you were editing. Start again from it so that save is
                    not undone; this replaces your edits, so copy anything you want to keep first.{" "}
                    <button type="button" className="link" onClick={() => openEditing(openForm(draft, false))}>
                      Start again
                    </button>
                  </p>
                )}
                {error && showingCurrent && (
                  <p className="error" role="alert">
                    {error}
                  </p>
                )}
              </ProtocolForm>
              </div>
            )}
          </Part>

          {tabbed && (
            <TabPanel prefix="scoping" id="directions" selected={scopingTab}>
              {viewing === "scoping" && currentStage === "scoping" && (
                <DirectionCards
                  slug={slug}
                  person={person}
                  revision={revision}
                  canDraft={status.status !== "awaiting_review" && status.status !== "approved"}
                  folded={draft?.version != null || status.status === "drafting"}
                  none="No directions were explored for this review. They are offered before the first draft."
                  onStarted={(message) => {
                    setRunFailure(null);
                    setNotice(message);
                    setRevision((n) => n + 1); // the person's own action: read again now, not after the burst
                  }}
                  onDrafting={() => setScopingTab("protocol")} // the draft arrives under Protocol
                  onError={(message) => setError(message)}
                  onFailed={(text, failed) => setRunFailure({ text, jobId: failed })}
                />
              )}
            </TabPanel>
          )}

          {viewing === "project" && <ProjectConfig slug={slug} person={person} spent={status.spent_usd} />}

          <Part tabbed={tabbed} id="sources" selected={scopingTab}>
            {(viewing === "project" || viewing === "scoping") && (currentStage === "project" || currentStage === "scoping") && (
              <PaperUpload slug={slug} person={person} papers={status.papers} onChanged={() => setRevision((n) => n + 1)} />
            )}
          </Part>

          {/* the dock stays a direct child of .stage-scroll: index.css drops the bottom padding with
              `.stage-scroll:has(> .dock)`, or the sticky footer would cover the last card */}
          {/* the library's own Next approves it (and starts the searches where they are on); no
              agent writes it, so there is nothing to send back: no second bar */}
          {showingCurrent && awaiting && checkpoint !== "gather.upload" && (
            <div className={checking ? "dock slim" : workFirst ? "dock work" : "dock"} role="group" aria-label="Your decision">
              {working && (
                <p className="hint dock-wide" role="status">
                  {working} You can decide once it has finished.
                </p>
              )}
              {queriesPending && unsavedQueries && (
                <p className="hint dock-wide" role="status">
                  {unsavedQueries === "checking"
                    ? "Your changes to the queries are being checked. Approve them once that is done."
                    : "Save or cancel your changes to the queries before approving them."}
                </p>
              )}
              {reviewHeld && (
                <p className="hint dock-wide" role="status">
                  Save or cancel the answer or note you are writing before approving: after the approval an answer
                  can no longer be saved.
                </p>
              )}
              <div className="decide-col">
                <div className="decide">
                  {queriesPending ? (
                    <button
                      type="button"
                      className="approve"
                      // approving now would run the saved queries, not the ones being typed (#243)
                      disabled={!canDecide || unsavedQueries !== false}
                      title={unsavedQueries ? "Save or cancel your changes to the queries first." : undefined}
                      onClick={() =>
                        void act(
                          () => api.approveQueries(slug, person.trim()),
                          (done) => setNotice(`Queries of plan v${done.approved_plan} approved. Run them on the Gather page.`, done),
                        )
                      }
                    >
                      Approve queries
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="approve"
                      disabled={!canDecide || reviewHeld}
                      onClick={() =>
                        void act(
                          () => api.approve(slug, checkpoint, person.trim()),
                          (done) => {
                            setView(stageOf(done.checkpoint));
                            setNotice(
                              done.done || done.checkpoint === "done"
                                ? "Approved. The review is complete."
                                : `Approved. ${stageLabel(stageOf(done.checkpoint))} is next.`,
                              done,
                            );
                          },
                          (message) => setRefusal({ checkpoint, message }),
                        )
                      }
                    >
                      {checkpoint === "project" ? "Start scoping" : approveLabel(checkpoint)}
                    </button>
                  )}
                </div>
                <p className="hint dock-note">
                  {checkpoint === "project"
                    ? "Uses the LLM, databases and budget above; you can change them later. Recorded with your name."
                    : checkpoint === "synthesis"
                      ? "Signs off the report and writes the exports below. Recorded with your name."
                      : "Your approval is recorded with your name."}
                </p>
              </div>
              {/* the page puts what is left here (Blockers); its room is kept until it does */}
              {workFirst && viewing !== "synthesis" && <div className="dock-left" ref={setDecisionSlot} />}
              {/* no agent writes the project settings, so there is nothing to send back */}
              {checkpoint !== "project" && (
                <div className="return">
                  <label className="send-back">
                    <span className={checking || workFirst ? "visually-hidden" : undefined}>Note for the agent</span>
                    <input
                      aria-label="Note for the agent"
                      placeholder={checking ? "Not right yet? Write a note for the agent" : workFirst ? "Not right? Say what to change" : "Not quite right? Say what should change"}
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    className="secondary"
                    disabled={!canDecide || note.trim() === ""}
                    onClick={() =>
                      void act(
                        () => api.sendBack(slug, checkpoint, person.trim(), note),
                        (sent) => {
                          setNote("");
                          setNotice("Sent back. The agent has your note.", sent);
                        },
                      )
                    }
                  >
                    Send back
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
  return (
    <Shell
      canWrite={!readOnly}
      held={checkpoint === "scoping" || checkpoint === "gather.upload" ? working : null}
      runHeld={runHeld}
      refused={recheck}
      slot={decisionSlot}
    >
      {page}
    </Shell>
  );
}

/** What every part of the page may ask for: whether the person may write, why a write waits, why a run cannot start, and
 * whom to tell of a refused one, and where to say what is left. The page is in it from the start,
 * while the review loads too: a wrapper added later would draw the stages anew, losing a click on one. */
function Shell({
  canWrite,
  held,
  runHeld,
  refused,
  slot = null,
  children,
}: {
  canWrite: boolean;
  held: string | null;
  runHeld: string | null;
  refused: (err: unknown) => void;
  slot?: HTMLElement | null;
  children: ReactNode;
}) {
  return (
    <CanWrite.Provider value={canWrite}>
      <Held.Provider value={held}>
        <RunHeld.Provider value={runHeld}>
          <Refused.Provider value={refused}>
            <DecisionSlot.Provider value={slot}>{children}</DecisionSlot.Provider>
          </Refused.Provider>
        </RunHeld.Provider>
      </Held.Provider>
    </CanWrite.Provider>
  );
}

/** Stages whose page opens on the work, with what is left said in the decision bar. */
const WORK_FIRST = new Set(["review", "appraisal", "synthesis"]);

/** Stages whose page draws its own draft, so the generic draft panel stays out. */
const OWN_PAGES = new Set(["gather", "filter", "review", "appraisal", "synthesis"]);

/** A part of the stage page that is a tab's panel while Scoping is tabbed. It is always the same
 * element, with or without the panel's role, so what is inside (an open form) is not drawn anew
 * when the person looks at another stage and comes back. */
function Part({ tabbed, id, selected, children }: { tabbed: boolean; id: string; selected: string; children: ReactNode }) {
  const panel = tabbed
    ? { role: "tabpanel", id: panelId("scoping", id), "aria-labelledby": tabId("scoping", id), hidden: id !== selected }
    : {};
  return <div {...panel}>{children}</div>;
}

const PAST_DOCS = new Set(["project", "scoping"]);

/** Scoping with a draft to check: one line on what to do and where this is in scoping's three
 * steps, in place of the next-step box (the Ink mock-up's "Draft to check"). */
function CheckTheDraft({ what }: { what: string }) {
  return (
    <section className="check-draft" aria-label="Next step">
      <p className="lede">{what}</p>
      <ol className="trail" aria-label="Scoping, step by step">
        <li className="done">
          <span className="trail-n" aria-hidden="true">
            ✓
          </span>
          Draft<span className="visually-hidden"> (done)</span>
        </li>
        <li aria-current="step">
          <span className="trail-n" aria-hidden="true">
            2
          </span>
          Check the draft
        </li>
        <li>
          <span className="trail-n" aria-hidden="true">
            3
          </span>
          Approve
        </li>
      </ol>
    </section>
  );
}

function NextStepNote({ step }: { step: NextStep }) {
  return (
    <section className={`next ${step.tone}`} aria-label="Next step">
      <span className="next-mark" aria-hidden="true">
        {step.tone === "agent" ? <span className="spinner" /> : step.tone === "problem" ? "!" : "→"}
      </span>
      <div>
        <h2>{step.title}</h2>
        <p>{step.body}</p>
      </div>
    </section>
  );
}

function AboutNote({ title, body }: { title: string; body: string }) {
  return (
    <section className="next info quiet-note" aria-label="About this stage">
      <span className="next-mark" aria-hidden="true">
        i
      </span>
      <div>
        <h2>{title}</h2>
        <p>{body}</p>
      </div>
    </section>
  );
}

function StageRail({
  checkpoint,
  checkpoints,
  viewing,
  onSelect,
}: {
  checkpoint: string;
  checkpoints?: string[];
  viewing: string;
  onSelect: (stage: string) => void;
}) {
  const stages = stagesFor(checkpoints);
  const currentIndex = checkpoint === "" ? -1 : positionIn(stages, checkpoint);
  return (
    <nav className="rail" aria-label="Review stages">
      <ol>
        {stages.map((stage, index) => {
          const state = index < currentIndex ? "done" : index === currentIndex ? "current" : "ahead";
          const sub =
            state === "done" ? "Done" : state === "current" ? (stepLabel(checkpoint, checkpoints) ?? "Now") : "";
          return (
            <li key={stage.id} className={`${state}${viewing === stage.id ? " viewing" : ""}`}>
              <button
                type="button"
                aria-label={stage.label}
                aria-current={state === "current" ? "step" : undefined}
                aria-pressed={viewing === stage.id}
                onClick={() => onSelect(stage.id)}
              >
                <span className="rail-mark" aria-hidden="true">
                  {state === "done" ? "✓" : index + 1}
                </span>
                <span className="rail-text">
                  <span>{stage.label}</span>
                  {sub && <span className="rail-sub">{sub}</span>}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

const SETTING_LABEL: Record<string, string> = {
  reviewers: "Reviewers",
  agent_may_exclude_alone: "Agent may exclude alone",
  human_checks: "What you check",
  quality_scoring: "Quality scoring",
  required_fields: "Required fields",
  reporting_checklist: "Reporting checklist",
  calibration_size: "Calibration",
};

function settingValue(key: string, value: unknown): string {
  if (Array.isArray(value)) return value.join(", ");
  if (key === "reviewers") return value === 2 ? "You, blind to the agent; disagreements adjudicated" : "One person";
  if (key === "agent_may_exclude_alone") return value ? "Yes" : "No. A person confirms every exclusion.";
  if (key === "quality_scoring") return value ? "On (not built yet)" : "Off";
  if (key === "calibration_size") return `The agent is checked against your labels on ${String(value)} papers first`;
  if (key === "human_checks") {
    const text = String(value);
    if (text === "all") return "Every paper";
    if (text === "unsure_and_includes") return "Papers the agent is unsure about, and every include";
    const spot = /^spot_check:([\d.]+)$/.exec(text);
    if (spot) return `A ${Math.round(Number(spot[1]) * 100)}% spot check`;
  }
  return String(value).replaceAll("_", " ");
}

function DraftPanel({
  draft,
  actions,
  onAddSuggestion,
}: {
  draft: Draft | null;
  /** Buttons for the document's head. */
  actions?: ReactNode;
  onAddSuggestion?: (id: string) => void;
}) {
  if (draft === null) return null;
  if (draft.settings) {
    return (
      <details className="settings">
        <summary>
          <h2>
            Rules for a <span className="capital">{draft.review_type ?? "this"}</span> review
          </h2>
          <span className="hint">Set by the review type. They decide what you check and what the agent may do.</span>
        </summary>
        <dl>
          {Object.entries(draft.settings)
            .filter(([key]) => key !== "name")
            .map(([key, value]) => (
              <div key={key}>
                <dt>{SETTING_LABEL[key] ?? key.replaceAll("_", " ")}</dt>
                <dd>{settingValue(key, value)}</dd>
              </div>
            ))}
        </dl>
      </details>
    );
  }
  if (draft.version != null && draft.text != null) {
    const title = DOCUMENT_LABELS[draft.document ?? "brief"] ?? "Draft";
    return (
      <ProtocolDocument
        title={title}
        version={draft.version}
        text={draft.text}
        note={draft.note}
        actions={actions}
        onAddSuggestion={onAddSuggestion}
      />
    );
  }
  return (
    <section className="empty-draft">
      {draft.note && <p>{draft.note}</p>}
      <p>
        Nothing drafted yet.{" "}
        {draft.checkpoint === "scoping" ? "The protocol shows up here for you to approve." : ""}
      </p>
    </section>
  );
}

const DOCUMENT_LABELS: Record<string, string> = {
  protocol: "Protocol",
  brief: "Brief",
  query_plan: "Query plan",
  snowball: "Snowball draft",
  report: "Report",
};
