// Screen 1 (SPEC §3.9): where the project is, its current draft, and the person's decisions.
// Approve and Send back exist only while the checkpoint awaits review, and always carry the
// person's id; the API (and behind it the stage machine) still decides.
import { useEffect, useRef, useState } from "react";
import AmendProtocol from "./AmendProtocol";
import { api, type Draft, type ProjectStatus } from "./api";
import { useProjectEvents } from "./events";
import DatabaseConnection from "./DatabaseConnection";
import CriteriaTrial from "./CriteriaTrial";
import DirectionCards from "./DirectionCards";
import FilterPage from "./FilterPage";
import ReportsPanel from "./ReportsPanel";
import SynthesisPage from "./SynthesisPage";
import ReviewPage from "./ReviewPage";
import Understanding from "./Understanding";
import GatherPage from "./GatherPage";
import GoBack from "./GoBack";
import LlmConnection, { LlmPill } from "./LlmConnection";
import PaperUpload from "./PaperUpload";
import ProjectConfig from "./ProjectConfig";
import ProtocolDocument from "./ProtocolDocument";
import ProtocolForm from "./ProtocolForm";
import { emptyProtocol, fromDraft, type ProtocolData } from "./protocolEdits";
import {
  GATHER_STEPS,
  RAIL_STAGES,
  STAGES,
  aboutStage,
  nextStep,
  railIndex,
  searchOn,
  stageIndex,
  stageLabel,
  stageOf,
  stageTitle,
  type NextStep,
} from "./stages";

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
}

export default function StageView({ slug, person, view: shownView, onView }: Props) {
  const [status, setStatus] = useState<ProjectStatus | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [editing, setEditing] = useState<Editing | null>(null);
  // the form opens below the page's other sections: bring it into view when it opens
  const formRef = useRef<HTMLDivElement>(null);
  const formOpen = editing !== null;
  useEffect(() => {
    if (formOpen) formRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  }, [formOpen]);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0); // bump to reload after an action
  const [ownView, setOwnView] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false); // the LLM pill's settings panel
  const view = onView ? (shownView ?? null) : ownView;
  const setView = onView ?? setOwnView;

  // anything recorded by the agent, the CLI or another tab reloads the view
  useProjectEvents(slug, () => setRevision((n) => n + 1));

  useEffect(() => {
    let current = true; // ignore answers that arrive after the project changed
    api
      .status(slug)
      .then(async (loaded) => {
        // a finished review has no checkpoint to show (the API refuses "done")
        const shown = loaded.checkpoint === "done" ? null : await api.draft(slug, loaded.checkpoint);
        if (!current) return;
        setStatus(loaded);
        setDraft(shown);
        setError(null); // a load that works clears a load that failed; a run's failure stays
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
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  // a finished stage that has a document (the settings, the approved protocol) can be read again
  const pastStage =
    status !== null && view !== null && PAST_DOCS.has(view) && view !== stageOf(status.checkpoint) ? view : null;
  const [past, setPast] = useState<{ stage: string; draft: Draft } | null>(null);
  // the adopted protocol, kept once read so an open Amend form survives a look at another stage
  const [adopted, setAdopted] = useState<Draft | null>(null);
  // the approved protocol, readable from every stage's page
  const [protocolOpen, setProtocolOpen] = useState(false);
  const [approved, setApproved] = useState<Draft | null>(null);
  useEffect(() => {
    if (!protocolOpen) return;
    let current = true;
    api
      .draft(slug, "scoping")
      .then((loaded) => {
        if (current) setApproved(loaded);
      })
      .catch((err: Error) => {
        if (current) setError(`The protocol could not be read: ${err.message}`);
      });
    return () => {
      current = false;
    };
  }, [slug, protocolOpen, status?.protocol_version]);
  const keepsAdopted = adopted !== null;
  useEffect(() => {
    // re-read it on every recorded event, on any stage: an amendment made elsewhere while the form
    // was hidden must show as stale the moment the person comes back, not after a reload
    if (!keepsAdopted) return;
    let current = true;
    api
      .draft(slug, "scoping")
      .then((loaded) => {
        if (current) setAdopted(loaded);
      })
      .catch(() => {}); // the copy already held stays; the stage view reports a failing project
    return () => {
      current = false;
    };
  }, [slug, keepsAdopted, revision]);
  useEffect(() => {
    if (pastStage === null) return;
    let current = true;
    api
      .draft(slug, pastStage)
      .then((loaded) => {
        if (!current) return;
        setPast({ stage: pastStage, draft: loaded });
        if (pastStage === "scoping") setAdopted(loaded);
      })
      .catch(() => {}); // the note above still says what the stage was; nothing to read is fine
    return () => {
      current = false;
    };
  }, [slug, pastStage, revision]);

  useEffect(() => {
    if (notice === null) return;
    const timer = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(timer);
  }, [notice]);

  async function act<T>(action: () => Promise<T>, after?: (result: T) => void) {
    setBusy(true);
    try {
      const result = await action();
      after?.(result);
      setError(null);
      setRevision((n) => n + 1);
    } catch (err) {
      setError((err as Error).message); // the API's own message
    } finally {
      setBusy(false);
    }
  }

  if (status === null) {
    return (
      <div className="stage">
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
    );
  }
  const awaiting = status.status === "awaiting_review";
  const named = person.trim() !== "";
  const canDecide = awaiting && named && !busy;
  const checkpoint = status.checkpoint;
  // before any draft, or after a send back or a failure, the person may write the protocol (H1-12a)
  const canWrite = checkpoint === "scoping" && (WRITABLE as readonly string[]).includes(status.status);
  const currentStage = stageOf(checkpoint);
  const viewing = view ?? currentStage;
  const showingCurrent = viewing === currentStage;
  // the draft moved on (another tab, the CLI) while the Edit form was open: saving would drop that version
  const editStale =
    editing !== null && !editing.writing && draft?.version != null && editing.version !== draft.version;
  const step = nextStep(status);
  // gather.search is reviewed twice: first its queries (approve-queries), then their results
  const queriesPending =
    checkpoint === "gather.search" && awaiting && draft?.checkpoint === checkpoint && !draft.queries_approved_by;

  return (
    <div className="stage">
      <StageRail checkpoint={checkpoint} viewing={viewing} onSelect={setView} />
      <div className="stage-column">
        <header className="stage-head">
          <div>
            <p className="eyebrow">{status.name}</p>
            <h1>{stageTitle(viewing)}</h1>
          </div>
          <p className="meta">
            <span className={`pill ${awaiting ? "you" : status.status}`} data-testid="position">
              {checkpoint} · {status.status.replaceAll("_", " ")}
            </span>
            {status.protocol_version > 0 ? (
              <button
                type="button"
                className="link protocol-link"
                aria-expanded={protocolOpen}
                title="Read the approved protocol"
                onClick={() => setProtocolOpen((open) => !open)}
              >
                protocol v{status.protocol_version}
              </button>
            ) : (
              <span>protocol v{status.protocol_version}</span>
            )}
            <span>
              {status.papers} {status.papers === 1 ? "paper" : "papers"}
            </span>
            <span title="Spent on agent calls so far">${status.spent_usd.toFixed(4)} spent</span>
            <LlmPill slug={slug} onOpen={() => setSettingsOpen((open) => !open)} />
          </p>
        </header>
        {protocolOpen && (
          <aside
            className="protocol-drawer"
            aria-label="Approved protocol"
            onKeyDown={(e) => {
              if (e.key === "Escape") setProtocolOpen(false);
            }}
          >
            <div className="protocol-drawer-head">
              <h2>Approved protocol</h2>
              <button type="button" className="secondary small" autoFocus onClick={() => setProtocolOpen(false)}>
                Close
              </button>
            </div>
            <div className="protocol-drawer-body">
              {approved?.version != null && typeof approved.text === "string" ? (
                <ProtocolDocument title="Protocol" version={approved.version} text={approved.text} />
              ) : (
                <p className="hint">Reading the protocol…</p>
              )}
            </div>
          </aside>
        )}
        <div className="stage-scroll">
          {notice && (
            <p className="notice" role="status">
              {notice}
            </p>
          )}
          {/* with the protocol form open the error shows by its Save button, which may be far below */}
          {error && !(editing !== null && showingCurrent) && (
            <p className="error" role="alert">
              {error}
            </p>
          )}

          {showingCurrent ? (
            <NextStepNote step={step} />
          ) : (
            <AboutNote {...aboutStage(viewing, checkpoint, searchOn(status))} />
          )}

          {settingsOpen && (
            <section className="settings-panel" aria-labelledby="settings-title">
              <div className="settings-panel-head">
                <h2 id="settings-title">Settings</h2>
                <button type="button" className="secondary small" onClick={() => setSettingsOpen(false)}>
                  Close
                </button>
              </div>
              <div className="connections">
                <LlmConnection slug={slug} person={person} />
                {searchOn(status) && <DatabaseConnection slug={slug} person={person} />}
              </div>
              <ProjectConfig slug={slug} person={person} spent={status.spent_usd} budget={false} />
            </section>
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
              onConfigure={() => setSettingsOpen(true)}
              onWentBack={(message) => {
                setNotice(message);
                setRevision((n) => n + 1);
              }}
              onOpenStage={setView}
            />
          ) : null}

          {viewing === "filter" && stageIndex(checkpoint) >= stageIndex("filter") && (
            <FilterPage
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => setRevision((n) => n + 1)}
            />
          )}

          {viewing === "review" && stageIndex(checkpoint) >= stageIndex("review") && (
            <ReviewPage
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => setRevision((n) => n + 1)}
            />
          )}

          {/* after sign-off the done view keeps the signed-off report and its downloads */}
          {(viewing === "synthesis" || viewing === "done") && stageIndex(checkpoint) >= stageIndex("synthesis") && (
            <SynthesisPage
              slug={slug}
              person={person}
              status={status}
              revision={revision}
              onChanged={() => setRevision((n) => n + 1)}
            />
          )}

          {(viewing === "synthesis" || viewing === "done") && <ReportsPanel slug={slug} revision={revision} />}

          {viewing === "scoping" &&
            currentStage === "scoping" &&
            draft?.version == null &&
            status.status !== "drafting" && <Understanding slug={slug} revision={revision} person={person} />}

          {viewing === "scoping" && currentStage === "scoping" && (
            <DirectionCards
              slug={slug}
              person={person}
              revision={revision}
              canDraft={status.status !== "awaiting_review" && status.status !== "approved"}
              folded={draft?.version != null || status.status === "drafting"}
              onStarted={(message) => setNotice(message)}
              onError={(message) => setError(message)}
            />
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
                  revision={revision}
                  onDone={(message) => {
                    setNotice(message);
                    setRevision((n) => n + 1);
                  }}
                />
              </div>
            )}

          {/* the project view is settings only: the review type's rules are not shown there */}
          {OWN_PAGES.has(viewing) || viewing === "project" ? null : showingCurrent ? (
            currentStage === "scoping" && status.status === "drafting" ? (
              <div className="skeleton tall" aria-hidden="true">
                <span />
                <span />
                <span />
                <span />
              </div>
            ) : editing !== null ? null /* the editor below takes the protocol's place */ : (
              <DraftPanel
                draft={draft}
                onAddSuggestion={
                  checkpoint === "scoping" && awaiting && named && !busy && editing === null // the open form's save would drop it
                    ? (id) =>
                        void act(
                          () => api.acceptSuggestion(slug, id, person.trim()),
                          (saved) => setNotice(`Added. Saved as protocol v${saved.protocol_version}.`),
                        )
                    : undefined
                }
                onEdit={
                  // the same as Edit protocol in the decision bar, where the protocol is read
                  checkpoint === "scoping" && awaiting && named && !busy && editing === null
                    ? () => setEditing(openForm(draft, false))
                    : undefined
                }
              />
            )
          ) : past !== null && past.stage === viewing && stageIndex(checkpoint) > STAGES.findIndex((s) => s.id === viewing) ? (
            <DraftPanel draft={past.draft} />
          ) : null}

          {/* in the protocol's place; kept mounted while open, hidden on another stage: leaving and coming back keeps the work */}
          {editing !== null && (
            <div hidden={!showingCurrent} ref={formRef}>
            <ProtocolForm
              key={`${editing.writing ? "write" : "edit"}-${editing.version ?? "new"}`}
              initial={editing.start}
              initialText={editing.text}
              startAsText={editing.asText}
              title={editing.writing ? "Write the protocol" : "Edit the protocol"}
              saveLabel={editing.writing ? "Save for review" : "Save as new version"}
              disabled={!named || busy || editStale || !(editing.writing ? canWrite : awaiting)}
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
                  <button type="button" className="link" onClick={() => setEditing(openForm(draft, false))}>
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

          {(viewing === "project" || viewing === "scoping") && (currentStage === "project" || currentStage === "scoping") && (
            <PaperUpload slug={slug} person={person} papers={status.papers} onChanged={() => setRevision((n) => n + 1)} />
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
                disabled={!named || busy}
                title={named ? undefined : "Enter your name above first"}
                onClick={() => setEditing(openForm(draft, true))}
              >
                Write the protocol yourself
              </button>
            </section>
          )}


          {/* the dock stays a direct child of .stage-scroll: index.css drops the bottom padding with
              `.stage-scroll:has(> .dock)`, or the sticky footer would cover the last card */}
          {showingCurrent && awaiting && (
            <div className="dock" role="group" aria-label="Your decision">
              {!named && (
                <p className="error dock-wide">
                  {checkpoint === "project"
                    ? "Enter your name above to start the review."
                    : "Enter your name above to approve or send back."}{" "}
                  <button type="button" className="link" onClick={() => document.getElementById("person")?.focus()}>
                    Add your name
                  </button>
                </p>
              )}
              <div className="decide-col">
                <div className="decide">
                  {queriesPending ? (
                    <button
                      type="button"
                      className="approve"
                      disabled={!canDecide}
                      onClick={() =>
                        void act(
                          () => api.approveQueries(slug, person.trim()),
                          (done) => setNotice(`Queries of plan v${done.approved_plan} approved. Run them on the Gather page.`),
                        )
                      }
                    >
                      Approve queries
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="approve"
                      disabled={!canDecide || editing !== null}
                      title={editing !== null ? "Save or cancel your edits first" : undefined}
                      onClick={() =>
                        void act(
                          () => api.approve(slug, checkpoint, person.trim()),
                          (done) => {
                            setView(stageOf(done.checkpoint));
                            setNotice(
                              done.done || done.checkpoint === "done"
                                ? "Approved. The review is complete."
                                : `Approved. ${stageLabel(stageOf(done.checkpoint))} is next.`,
                            );
                          },
                        )
                      }
                    >
                      {checkpoint === "project" ? "Start scoping" : `Approve ${APPROVE_WHAT[checkpoint] ?? checkpoint}`}
                    </button>
                  )}
                  {checkpoint === "scoping" && editing === null && (
                    <button
                      type="button"
                      className="secondary"
                      disabled={!canDecide}
                      onClick={() => setEditing(openForm(draft, false))}
                    >
                      Edit protocol
                    </button>
                  )}
                </div>
                <p className="hint dock-note">
                  {checkpoint === "project"
                    ? "Recorded with your name. The LLM pill at the top opens the settings."
                    : checkpoint === "synthesis"
                      ? "Signs off the report and writes the exports below. Recorded with your name."
                      : "Your approval is recorded with your name."}
                </p>
              </div>
              {/* no agent writes the project settings, so there is nothing to send back */}
              {checkpoint !== "project" && (
                <div className="return">
                  <label className="send-back">
                    Note for the agent
                    <input
                      aria-label="Note for the agent"
                      placeholder="Not quite right? Say what should change"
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
                        () => {
                          setNote("");
                          setNotice("Sent back. The agent has your note.");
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
}

const APPROVE_WHAT: Record<string, string> = {
  project: "settings",
  scoping: "scoping",
  "gather.upload": "the library",
  "gather.search": "the search results",
  "gather.snowball": "the selection",
  filter: "the screening",
  review: "the review",
  synthesis: "the report",
};

/** Stages whose page draws its own draft, so the generic draft panel stays out. */
const OWN_PAGES = new Set(["gather", "filter", "review", "synthesis"]);

const PAST_DOCS = new Set(["project", "scoping"]);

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
  viewing,
  onSelect,
}: {
  checkpoint: string;
  viewing: string;
  onSelect: (stage: string) => void;
}) {
  const currentIndex = checkpoint === "" ? -1 : railIndex(checkpoint);
  // the settings step has no place on the rail: a review still in it is shown at Scoping
  const shown = viewing === "project" ? "scoping" : viewing;
  return (
    <nav className="rail" aria-label="Review stages">
      <ol>
        {RAIL_STAGES.map((stage, index) => {
          const state = index < currentIndex ? "done" : index === currentIndex ? "current" : "ahead";
          const sub =
            state === "done"
              ? "Done"
              : state === "current"
                ? checkpoint === "project"
                  ? "Start"
                  : (GATHER_STEPS[checkpoint] ?? "Now")
                : "";
          return (
            <li key={stage.id} className={`${state}${shown === stage.id ? " viewing" : ""}`}>
              <button
                type="button"
                aria-label={stage.label}
                aria-current={state === "current" ? "step" : undefined}
                aria-pressed={shown === stage.id}
                onClick={() => onSelect(checkpoint === "project" && stage.id === "scoping" ? "project" : stage.id)}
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
  if (key === "reviewers") return value === 2 ? "Two people, independently (not built yet)" : "One person";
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
  onAddSuggestion,
  onEdit,
}: {
  draft: Draft | null;
  onAddSuggestion?: (id: string) => void;
  onEdit?: () => void;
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
        onAddSuggestion={onAddSuggestion}
        onEdit={onEdit}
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
