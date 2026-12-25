// The Gather stage (SPEC §3.8): upload the person's PDFs, search the databases with queries the
// person approves, then follow citations. Each step's run is a background job on the server; the
// page polls it and reloads when it ends. Approve and Send back stay in the decision dock.
// While the server's searching is switched off (H2-16), Gather is the Upload step alone: a bar with
// the one decision (move on to screening, or go back) above the library as a full-width table.
import { useCanAct } from "./access";
import { useEffect, useState } from "react";
import {
  api,
  type Draft,
  type Identification,
  type Paper,
  type ProjectStatus,
  type PlanEdit,
  type QueryPlan,
  type SearchRunRow,
  type ServerConfig,
  type SnowballDraft,
} from "./api";
import GoBack from "./GoBack";
import ImportExport from "./ImportExport";
import PaperViewer from "./PaperViewer";
import { LibraryPanel, LibraryWorkspace, PaperLink, Working, type OpenPaper } from "./PaperUpload";
import GapAnalysis from "./GapAnalysis";
import LibraryMetadata from "./LibraryMetadata";
import { CONNECTOR_LABEL, connectorLabel, useReviewConfig } from "./reviewConfig";
import { useJob } from "./useJob";
import { searchOn, stageIndex } from "./stages";


/** Edits of the query plan that are not saved: open in the form, or being checked by a save. */
export type QueryEdits = false | "open" | "checking";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** The current checkpoint's draft (what ``literate show`` prints). */
  draft: Draft | null;
  /** Something changed on the server: reload the status and the draft. */
  onChanged: () => void;
  /** Open the Project page, where the databases are chosen. */
  onConfigure: () => void;
  /** The person went back to a finished step: reload and say so. */
  onWentBack: (message: string) => void;
  /** Show another stage's page, such as Filter once the library is approved (H9-1c). */
  onOpenStage?: (stage: string) => void;
  /** Told whether edits of the query plan are open and unsaved, so Approve queries can wait (#243). */
  onUnsavedQueries?: (edits: QueryEdits) => void;
}

const STEPS = [
  { id: "gather.upload", title: "Upload", about: "Your own PDFs. They are also the seed papers the searches are checked against." },
  { id: "gather.search", title: "Search", about: "A query for each database, built from the protocol. You approve the queries, then the results." },
  { id: "gather.snowball", title: "Snowball", about: "References and citing papers of the library. The agent proposes, you approve what comes in." },
] as const;

/** Gather while searching is switched off: Upload alone. */
const UPLOAD_ONLY = [
  { id: "gather.upload", title: "Upload", about: "Your own PDFs: the papers this review screens. Searching the databases is switched off." },
] as const;

export default function GatherPage({ slug, person, status, draft, onChanged, onConfigure, onWentBack, onOpenStage, onUnsavedQueries }: Props) {
  const current = status.checkpoint;
  const search = searchOn(status);
  const steps: readonly { id: string; title: string; about: string }[] = search ? STEPS : UPLOAD_ONLY;
  // past gather (filter onwards) every step is done; before it (scoping) every step is ahead. A
  // search step left current while searching is off counts as past Upload, so Upload offers Go back.
  const shown = steps.findIndex((s) => s.id === current);
  const at = current.startsWith("gather.")
    ? shown >= 0
      ? shown
      : steps.length
    : stageIndex(current) > stageIndex("gather.upload")
      ? steps.length
      : -1;
  const stranded = !search && (current === "gather.search" || current === "gather.snowball");
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobLabel, setJobLabel] = useState<string | null>(null); // what the running job is doing
  const [error, setError] = useState<string | null>(null);
  const [viewing, setViewing] = useState<{ paper: Paper; inLibrary: boolean } | null>(null);
  const named = useCanAct(person);
  const onOpen = (paper: Paper, inLibrary: boolean) => setViewing({ paper, inLibrary });

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  async function start(run: () => Promise<{ job_id: string }>, label: string | null = null) {
    setError(null);
    try {
      setJobLabel(label);
      setJobId((await run()).job_id);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const props = { slug, person, named, status, draft, running: jobId !== null, jobLabel, start, onChanged, setError, onOpen, onUnsaved: onUnsavedQueries };
  const viewer = viewing && (
    <PaperViewer
      key={viewing.paper.id}
      slug={slug}
      paper={viewing.paper}
      inLibrary={viewing.inLibrary}
      onClose={() => setViewing(null)}
      person={person}
    />
  );

  if (!search) {
    // Upload alone: the library is the page, with the one decision (move on, or go back) above it.
    const state = at > 0 ? "done" : at === 0 ? "current" : "ahead";
    return (
      <div className="gather-page upload-only">
        {stranded && (
          <p className="notice" role="status">
            Searching is switched off, so papers come in by upload only. Go back to Upload below and approve the library
            again to move on to screening.
          </p>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className={`upload-bar ${state}`}>
          <div className="upload-bar-text">
            <h2>
              Upload {state === "done" && <span className="pill approved">Done</span>}
            </h2>
            <p>
              {state === "done"
                ? `The library of ${status.papers === 1 ? "1 paper" : `${status.papers} papers`} was approved and went on to screening.`
                : state === "ahead"
                  ? "Upload opens once the protocol is approved. You can already add the PDFs you have."
                  : status.status === "awaiting_review"
                    ? "The library is ready for your check. Papers you add now come back to you to check again."
                    : "Add the PDFs this review will screen."}
            </p>
          </div>
          {state === "done" && (
            <div className="upload-bar-actions">
              <GoBack slug={slug} person={person} to="gather.upload" label="Upload" onDone={onWentBack} />
              {onOpenStage && (
                <button type="button" onClick={() => onOpenStage("filter")}>
                  Go to Filter <span aria-hidden="true">→</span>
                </button>
              )}
            </div>
          )}
          {current === "gather.upload" && status.papers > 0 && (
            <NextStep {...props} search={false} onDone={() => onOpenStage?.("filter")} />
          )}
        </div>
        <ImportExport
          slug={slug}
          person={person}
          canImport={current === "gather.upload"}
          reopens={current === "gather.upload" && status.status === "awaiting_review"}
          onChanged={onChanged}
        />
        <GapAnalysis slug={slug} person={person} papers={status.papers} />
        <LibraryWorkspace
          slug={slug}
          person={person}
          papers={status.papers}
          canUpload={stageIndex(current) < stageIndex("filter")}
          onChanged={onChanged}
          onOpen={onOpen}
        />
        <LibraryMetadata slug={slug} papers={status.papers} onOpen={onOpen} />
        {viewer}
      </div>
    );
  }

  return (
    <div className="gather-page">
      <Databases onConfigure={onConfigure} slug={slug} />
      {stranded && (
        <p className="notice" role="status">
          Searching is switched off, so papers come in by upload only. Go back to Upload below and approve the library
          again to move on to screening.
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="gather-layout">
        <div className="gather-main">
          <ol className="gather">
            {steps.map((step, index) => {
              const state = index < at ? "done" : index === at ? "current" : "ahead";
              return (
                <li key={step.id} className={state} aria-current={state === "current" ? "step" : undefined}>
                  <span className="gather-n" aria-hidden="true">
                    {state === "done" ? "✓" : index + 1}
                  </span>
                  <div>
                    <h2>
                      {step.title}
                      {state === "done" && <span className="pill approved">Done</span>}
                    </h2>
                    {state !== "current" && <p>{step.about}</p>}
                    {state === "done" && (
                      <GoBack slug={slug} person={person} to={step.id} label={step.title} onDone={onWentBack} />
                    )}
                    {state === "current" && step.id === "gather.upload" && <UploadStep {...props} />}
                    {state === "current" && step.id === "gather.search" && <SearchStep {...props} />}
                    {state === "current" && step.id === "gather.snowball" && <SnowballStep {...props} />}
                  </div>
                </li>
              );
            })}
          </ol>
          {/* with searching on, an empty library goes on too: the searches can fill it (H13-1d) */}
          {current === "gather.upload" && <NextStep {...props} search={search} />}
          <ImportExport
            slug={slug}
            person={person}
            canImport={current === "gather.upload"}
            reopens={current === "gather.upload" && status.status === "awaiting_review"}
            onChanged={onChanged}
          />
          <GapAnalysis slug={slug} person={person} papers={status.papers} />
        </div>
        <LibraryPanel
          title="Library"
          slug={slug}
          person={person}
          papers={status.papers}
          canUpload={stageIndex(current) < stageIndex("filter")}
          onChanged={onChanged}
          onOpen={onOpen}
        />
      </div>
      <LibraryMetadata slug={slug} papers={status.papers} onOpen={onOpen} />
      {viewer}
    </div>
  );
}

interface StepProps {
  slug: string;
  person: string;
  named: boolean;
  status: ProjectStatus;
  draft: Draft | null;
  running: boolean;
  /** What the running job is doing, when its starter said. */
  jobLabel: string | null;
  start: (run: () => Promise<{ job_id: string }>, label?: string | null) => Promise<void>;
  onChanged: () => void;
  setError: (message: string | null) => void;
  onOpen: OpenPaper;
  /** Told whether edits of the query plan are open and unsaved (#243). */
  onUnsaved?: (edits: QueryEdits) => void;
}

function Databases({ slug, onConfigure }: { slug: string; onConfigure: () => void }) {
  const { config, error } = useReviewConfig(slug);
  const [server, setServer] = useState<ServerConfig | null>(null);
  useEffect(() => {
    let current = true;
    api
      .config()
      .then((loaded) => {
        if (current && Array.isArray(loaded?.connectors)) setServer(loaded);
      })
      .catch(() => {}); // the line below just says less
    return () => {
      current = false;
    };
  }, []);
  if (error) {
    return (
      <p className="error" role="alert">
        This review's database choice cannot be read: {error}
      </p>
    );
  }
  if (server === null || config === null) return null;
  const ready = server.connectors.filter((c) => c.ready).map((c) => c.name);
  const used = config.databases === null ? ready : config.databases.filter((name) => ready.includes(name));
  return (
    <p className="databases-line">
      <span>
        {used.length === 0 ? (
          <strong>No database can run for this review.</strong>
        ) : (
          <>
            Searches can use <strong>{used.map(connectorLabel).join(", ")}</strong>
            {config.databases === null ? " (every database that can run here)" : ""}. A database can still
            refuse requests; Test connections shows which answer.
          </>
        )}
      </span>{" "}
      <button type="button" className="link" onClick={onConfigure}>
        Choose and test them on the Project page
      </button>
    </p>
  );
}

/**
 * A run this page is not tracking left the step drafting: it crashed (the next run resumes where
 * it stopped) or is still going from the terminal or another tab (then running again is refused).
 */
function Unfinished({ what, action, disabled, onRun }: { what: string; action: string; disabled: boolean; onRun: () => void }) {
  return (
    <div className="step-body">
      <p>
        {what} has not finished. It may still be running from the terminal or another tab; if it stopped, resume
        it here and it picks up where it stopped.
      </p>
      <button type="button" disabled={disabled} onClick={onRun}>
        {action}
      </button>
    </div>
  );
}

/** A draft whose structured form the server could not read: show its text so it can be reviewed. */
function RawDraft({ draft }: { draft: Draft | null }) {
  if (typeof draft?.text !== "string") return null;
  return (
    <pre className="raw-draft" data-testid="raw-draft">
      {draft.text}
    </pre>
  );
}

function Instruction({
  label,
  action,
  disabled,
  onRun,
}: {
  label: string;
  action: string;
  disabled: boolean;
  onRun: (request: string) => void;
}) {
  const [request, setRequest] = useState("");
  return (
    <div className="run-row">
      <input
        aria-label={label}
        placeholder="Optional: anything the agent should know"
        value={request}
        onChange={(e) => setRequest(e.target.value)}
      />
      <button type="button" disabled={disabled} onClick={() => onRun(request)}>
        {action}
      </button>
    </div>
  );
}

// ---- upload -------------------------------------------------------------------------------------

function UploadStep({ status }: StepProps) {
  return (
    <div className="step-body">
      <p>
        {status.status === "awaiting_review"
          ? "The library is ready for your check. Papers you add in the Library panel come back to you to check again."
          : "Add the PDFs you already have with Add PDFs in the Library panel. Text is read page by page, so answers can cite pages later."}
      </p>
    </div>
  );
}

/**
 * Under the steps, bottom right: approve the library as the person, then start the query agent, or
 * (searching switched off) move on to screening.
 */
function NextStep({
  slug,
  person,
  status,
  start,
  onChanged,
  setError,
  search,
  onDone,
}: StepProps & { search: boolean; /** The library was approved and nothing else is started. */ onDone?: () => void }) {
  const papers = status.papers;
  const awaiting = status.status === "awaiting_review";
  const [advancing, setAdvancing] = useState(false);
  const named = useCanAct(person);

  async function next() {
    setError(null);
    setAdvancing(true);
    try {
      if (!awaiting) await api.submitLibrary(slug, person.trim());
      await api.approve(slug, "gather.upload", person.trim());
      if (search) await start(() => api.run(slug, "gather.search"));
      else onDone?.(); // the library went on to screening: show the Filter page
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setAdvancing(false);
      onChanged();
    }
  }

  return (
    <div className="gather-next">
      <span className="quiet">
        {search && papers === 0 ? (
          <>
            Goes on without uploaded papers, with your name: the agent drafts and tests a query for each database.
            With no papers you already know, it cannot check that the queries find them, so upload a few first if you can.
          </>
        ) : (
          <>
            Approves the library of {papers === 1 ? "1 paper" : `${papers} papers`} with your name
            {search ? ", and the agent drafts and tests a query for each database." : ", and moves on to screening."}
          </>
        )}
      </span>
      <button type="button" disabled={!named || advancing} onClick={() => void next()}>
        {search ? "Next: search the databases" : "Next: screen the papers"} <span aria-hidden="true">→</span>
      </button>
    </div>
  );
}

// ---- search -------------------------------------------------------------------------------------

function SearchStep({ slug, person, named, status, draft, running, jobLabel, start, onOpen, onUnsaved }: StepProps) {
  const plan = (draft?.plan ?? null) as QueryPlan | null;
  // The edits of the plan are held here, not in PlanView: this step shows "Checking your queries…"
  // in the view's place while a save runs, and a save that fails must give the typed text back
  // (#243). They belong to one plan version: a new version (a save that worked) starts with none.
  const version = String(draft?.version ?? "");
  const [edits, setEdits] = useState<{ version: string; draft: PlanDraft }>({ version, draft: NO_EDITS });
  const planDraft = edits.version === version ? edits.draft : NO_EDITS;
  const unsaved = editsOpen(planDraft);
  // "checking" while the save's job runs: the edits are neither saved nor on screen to cancel
  const editing = !unsaved ? false : running ? "checking" : "open";
  useEffect(() => {
    onUnsaved?.(editing);
    return () => onUnsaved?.(false);
  }, [editing, onUnsaved]);
  const approvedBy = typeof draft?.queries_approved_by === "string" ? draft.queries_approved_by : null;
  const runs = (Array.isArray(draft?.runs) ? draft.runs : []) as SearchRunRow[];
  const counts = (draft?.identification ?? null) as Identification | null;
  const state = status.status;

  if (running)
    return <Working text={jobLabel ?? (approvedBy ? "Running the approved queries…" : "The agent is drafting and pilot-testing the queries…")} />;
  if (state === "drafting" && (!approvedBy || runs.length > 0)) {
    return (
      <Unfinished
        what={approvedBy ? "Running the searches" : "Drafting the queries"}
        action={approvedBy ? "Resume the searches" : "Resume drafting the queries"}
        disabled={!named}
        onRun={() => void start(() => api.run(slug, "gather.search"))}
      />
    );
  }

  if (state === "awaiting_review" && !approvedBy) {
    return (
      <div className="step-body">
        <p>
          Check the queries and edit any of them. <strong>Approve queries</strong> below runs them on each database;
          send them back with a note to have the agent revise them.
        </p>
        {plan ? (
          <PlanView
            plan={plan}
            edit={{
              named,
              draft: planDraft,
              setDraft: (next) => setEdits({ version, draft: next }),
              save: (changes) =>
                start(
                  () => api.editPlan(slug, person.trim(), changes),
                  changes.queries.length + changes.remove.length > 0 ? "Checking your queries on each database…" : "Saving your keywords…",
                ),
            }}
          />
        ) : (
          <RawDraft draft={draft} />
        )}
      </div>
    );
  }
  if (state === "awaiting_review") {
    return (
      <div className="step-body">
        <p>The searches ran. Approve the results below to add them to the library, or send them back.</p>
        <RunsTable slug={slug} runs={runs} counts={counts} onOpen={onOpen} />
        {plan && (
          <details className="source">
            <summary>The approved queries</summary>
            <PlanView plan={plan} />
          </details>
        )}
      </div>
    );
  }
  if (approvedBy && state !== "sent_back") {
    return (
      <div className="step-body">
        <p>
          {approvedBy} approved the queries.{" "}
          {state === "failed" ? "The last run stopped; running again resumes where it stopped." : "Run them now."}
        </p>
        <button type="button" disabled={!named} onClick={() => void start(() => api.run(slug, "gather.search"))}>
          {state === "failed" ? "Run the searches again" : "Run the searches"}
        </button>
        {runs.length > 0 ? <RunsTable slug={slug} runs={runs} counts={counts} onOpen={onOpen} /> : <Identified counts={counts} />}
        {plan && <PlanView plan={plan} />}
      </div>
    );
  }
  return (
    <div className="step-body">
      <p>
        The agent builds a query for each database from the approved protocol, then runs a small pilot search
        to check the hit counts and whether your seed papers are found.
      </p>
      <Instruction
        label="Instructions for the query agent"
        action={plan ? "Draft the queries again" : "Draft the queries"}
        disabled={!named}
        onRun={(request) => void start(() => api.run(slug, "gather.search", request))}
      />
      {/* with no plan file left, the records already merged are still counted and said (#308) */}
      <Identified counts={counts} />
      {plan && (
        <details className="source">
          <summary>The previous plan (v{String(draft?.version ?? "")})</summary>
          <PlanView plan={plan} />
        </details>
      )}
    </div>
  );
}

/** The names of a plan's queries: "arXiv query", and "arXiv query 2" for a database's second. */
function queryNames(queries: { database: string }[]): string[] {
  const seen: Record<string, number> = {};
  return queries.map((q) => {
    seen[q.database] = (seen[q.database] ?? 0) + 1;
    return `${connectorLabel(q.database)} query${seen[q.database] > 1 ? ` ${seen[q.database]}` : ""}`;
  });
}

type ConceptDraft = { name: string; terms: string };

/** Keywords as typed, one per line, without blanks or repeats. */
function termsOf(text: string): string[] {
  return [...new Set(text.split("\n").map((t) => t.trim()).filter(Boolean))];
}

/** The edits open on a query plan. Queries are keyed by their position: a database may have several (H13-1b). */
interface PlanDraft {
  drafts: Record<number, string>;
  removed: number[];
  added: { database: string; query: string }[];
  concepts: ConceptDraft[] | null;
}
const NO_EDITS: PlanDraft = { drafts: {}, removed: [], added: [], concepts: null };

/** Whether any edit of the plan is open (typed, added or removed, saved or not). */
function editsOpen(d: PlanDraft): boolean {
  return Object.keys(d.drafts).length + d.added.length + d.removed.length > 0 || d.concepts !== null;
}

interface PlanEditing {
  named: boolean;
  save: (changes: PlanEdit) => Promise<void>;
  /** The open edits, held by the caller so they outlive this view while a save runs (#243). */
  draft: PlanDraft;
  setDraft: (draft: PlanDraft) => void;
}

/**
 * The plan. With ``edit`` (H2-14, H13-1c) the person can change the keywords, edit, add and remove
 * queries, and save every pending change at once; the server checks the queries again.
 */
function PlanView({ plan, edit }: { plan: QueryPlan; edit?: PlanEditing }) {
  const value = edit?.draft ?? NO_EDITS;
  const { drafts, removed, added, concepts } = value;
  const change = (part: Partial<PlanDraft>) => edit?.setDraft({ ...value, ...part });
  const setDrafts = (next: PlanDraft["drafts"]) => change({ drafts: next });
  const setRemoved = (next: number[]) => change({ removed: next });
  const setAdded = (next: PlanDraft["added"]) => change({ added: next });
  const setConcepts = (next: ConceptDraft[] | null) => change({ concepts: next });
  const names = queryNames(plan.queries);
  const kept = plan.queries.length - removed.length;
  const changed = plan.queries
    .map((q, i) => ({ database: q.database, query: drafts[i], was: q.query, index: i }))
    .filter((c) => c.query !== undefined && c.query !== c.was && !removed.includes(c.index));
  const newConcepts = concepts?.map((c) => ({ name: c.name.trim(), terms: termsOf(c.terms) })) ?? null;
  const conceptsChanged = newConcepts !== null && JSON.stringify(newConcepts) !== JSON.stringify(plan.concepts);
  const queriesTouched = changed.length + added.length + removed.length;
  const invalid =
    changed.some((c) => !c.query.trim()) ||
    added.some((a) => !a.query.trim()) ||
    (newConcepts !== null && (newConcepts.length === 0 || newConcepts.some((c) => !c.name || c.terms.length === 0)));
  const open = editsOpen(value);
  // what the save will do, from what will be sent: only keywords, or queries to check again
  const keywordsOnly = queriesTouched === 0 && concepts !== null;
  const cancel = () => edit?.setDraft(NO_EDITS);
  const save = () =>
    edit?.save({
      queries: [
        ...changed.map((c) => ({ database: c.database, query: c.query, was: c.was })),
        ...added.map((a) => ({ database: a.database, query: a.query, add: true })),
      ],
      remove: removed.map((i) => ({ database: plan.queries[i].database, query: plan.queries[i].query })),
      ...(conceptsChanged ? { concepts: newConcepts } : {}),
    });
  return (
    <div className="plan">
      <div className="query-head">
        <h3>Concepts and keywords</h3>
        {edit && concepts === null && (
          <button
            type="button"
            className="link"
            disabled={!edit.named}
            onClick={() => setConcepts(plan.concepts.map((c) => ({ name: c.name, terms: c.terms.join("\n") })))}
          >
            Edit the keywords
          </button>
        )}
      </div>
      {concepts === null ? (
        <ul className="concepts">
          {plan.concepts.map((concept, i) => (
            <li key={i}>
              <strong>{concept.name}</strong>: {concept.terms.join(" · ")}
            </li>
          ))}
        </ul>
      ) : (
        <ul className="concepts concept-edit">
          {concepts.map((concept, i) => {
            const set = (change: Partial<ConceptDraft>) => setConcepts(concepts.map((c, n) => (n === i ? { ...c, ...change } : c)));
            return (
              <li key={i}>
                <input aria-label={`Concept ${i + 1}`} value={concept.name} onChange={(e) => set({ name: e.target.value })} />
                <textarea
                  aria-label={`Keywords of concept ${i + 1}`}
                  rows={Math.max(2, concept.terms.split("\n").length)}
                  value={concept.terms}
                  onChange={(e) => set({ terms: e.target.value })}
                />
                <button type="button" className="link" aria-label={`Remove concept ${i + 1}`} disabled={concepts.length === 1} onClick={() => setConcepts(concepts.filter((_, n) => n !== i))}>
                  Remove
                </button>
              </li>
            );
          })}
          <li>
            <button type="button" className="link" onClick={() => setConcepts([...concepts, { name: "", terms: "" }])}>
              Add a concept
            </button>
            <span className="hint"> One keyword per line. The keywords are your record of the search's vocabulary; changing them does not change a query.</span>
          </li>
        </ul>
      )}
      <h3>Queries</h3>
      <ul className="queries">
        {plan.queries.map((q, i) => {
          const editing = edit !== undefined && drafts[i] !== undefined;
          const gone = removed.includes(i);
          return (
            <li key={i} className={gone ? "query-removed" : undefined}>
              <div className="query-head">
                <strong>{connectorLabel(q.database)}</strong>
                {q.check && <PilotLine check={q.check} />}
                {edit && !editing && !gone && (
                  <button
                    type="button"
                    className="link"
                    disabled={!edit.named}
                    aria-label={`Edit the ${names[i]}`}
                    onClick={() => setDrafts({ ...drafts, [i]: q.query })}
                  >
                    Edit
                  </button>
                )}
                {edit && !gone && (
                  <button
                    type="button"
                    className="link"
                    disabled={!edit.named || kept + added.length <= 1}
                    aria-label={`Remove the ${names[i]}`}
                    onClick={() => setRemoved([...removed, i])}
                  >
                    Remove
                  </button>
                )}
                {gone && (
                  <button type="button" className="link" aria-label={`Keep the ${names[i]}`} onClick={() => setRemoved(removed.filter((n) => n !== i))}>
                    Removed when you save. Keep it
                  </button>
                )}
              </div>
              {editing && !gone ? (
                <textarea
                  className="query-edit"
                  aria-label={names[i]}
                  rows={3}
                  value={drafts[i]}
                  onChange={(e) => setDrafts({ ...drafts, [i]: e.target.value })}
                />
              ) : (
                <code className="query">{q.query}</code>
              )}
              {q.rationale && <p className="hint">{q.rationale}</p>}
            </li>
          );
        })}
        {added.map((a, i) => {
          const set = (change: Partial<{ database: string; query: string }>) => setAdded(added.map((x, n) => (n === i ? { ...x, ...change } : x)));
          return (
            <li key={`new-${i}`}>
              <div className="query-head">
                <select aria-label={`Database of your query ${i + 1}`} value={a.database} onChange={(e) => set({ database: e.target.value })}>
                  {Object.keys(CONNECTOR_LABEL).map((name) => (
                    <option key={name} value={name}>
                      {connectorLabel(name)}
                    </option>
                  ))}
                </select>
                <button type="button" className="link" aria-label={`Drop your query ${i + 1}`} onClick={() => setAdded(added.filter((_, n) => n !== i))}>
                  Drop
                </button>
              </div>
              <textarea className="query-edit" aria-label={`Your query ${i + 1}`} rows={3} value={a.query} onChange={(e) => set({ query: e.target.value })} />
            </li>
          );
        })}
      </ul>
      {edit && (
        <button type="button" className="link" disabled={!edit.named} onClick={() => setAdded([...added, { database: plan.queries[0].database, query: "" }])}>
          Add a query of your own
        </button>
      )}
      {edit && open && (
        <div className="query-save">
          <button type="button" disabled={!edit.named || invalid || (queriesTouched === 0 && !conceptsChanged)} onClick={() => void save()}>
            {keywordsOnly ? "Save the keywords" : changed.length <= 1 && added.length + removed.length === 0 ? "Save and check the query" : "Save and check the queries"}
          </button>
          <button type="button" className="secondary" onClick={cancel}>
            Cancel
          </button>
          <span className="hint">
            {keywordsOnly
              ? "Saving keywords runs no search."
              : "Every query runs once on its database when you save. Save before you approve."}
          </span>
        </div>
      )}
      {plan.recall !== null && (
        <p className="hint">
          Seed papers found by the pilot searches: {Math.round(plan.recall * 100)}%
          {plan.missed_seeds.length > 0 ? ` (missed: ${plan.missed_seeds.join(", ")})` : ""}
        </p>
      )}
      {plan.notes && <p className="doc-note">{plan.notes}</p>}
      {(plan.perspectives ?? []).length > 0 && (
        <section className="perspectives" aria-label="Perspectives the queries may miss">
          <h3>Perspectives the agent's queries may miss</h3>
          <p className="hint">The agent's own reading of what the queries it drafted leave out; it is not updated when you edit a query. You decide whether the search should cover them.</p>
          <ul className="concepts">
            {(plan.perspectives ?? []).map((view, i) => (
              <li key={i}>
                <span className="perspective-kind">{PERSPECTIVE_KINDS[view.kind] ?? PERSPECTIVE_KINDS.other}</span> <strong>{view.name}</strong>
                <p>{view.why}</p>
                {view.terms.length > 0 && <p className="hint">Terms: {view.terms.join(" · ")}</p>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** As ``PERSPECTIVE_KINDS`` of ``literate.core.queryplan``. */
const PERSPECTIVE_KINDS: Record<string, string> = {
  field: "Another field's terms",
  synonyms: "Other words for the same thing",
  opposing: "An opposing view",
  other: "Something else",
};

function PilotLine({ check }: { check: NonNullable<QueryPlan["queries"][number]["check"]> }) {
  if (check.status !== "ok") return <span className="rt-status off">{`Pilot ${check.status}: ${check.reason ?? ""}`}</span>;
  const hits = check.total === null ? "hits unknown" : `${check.total.toLocaleString()} hits`;
  const seeds = check.found_seeds.length + check.missed_seeds.length;
  return (
    <span className="rt-status ok">
      {hits}
      {seeds > 0 ? ` · ${check.found_seeds.length} of ${seeds} seeds found` : ""}
    </span>
  );
}

function RunsTable({
  slug,
  runs,
  counts,
  onOpen,
}: {
  slug: string;
  runs: SearchRunRow[];
  counts: Identification | null;
  onOpen: OpenPaper;
}) {
  const [shown, setShown] = useState<string | null>(null);
  return (
    <>
      <table className="data">
        <caption>Search results</caption>
        <thead>
          <tr>
            <th scope="col">Database</th>
            <th scope="col">Status</th>
            <th scope="col">Retrieved</th>
            <th scope="col">Total hits</th>
            <th scope="col">
              <span className="visually-hidden">Papers</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.run_id}>
              <td>{connectorLabel(run.database)}</td>
              <td>{run.reason ? `${run.status}: ${run.reason}` : run.status}</td>
              <td>{run.hits}</td>
              <td>{run.total === null ? "—" : run.total.toLocaleString()}</td>
              <td>
                {run.hits > 0 && (
                  <button
                    type="button"
                    className="link"
                    aria-expanded={shown === run.run_id}
                    onClick={() => setShown(shown === run.run_id ? null : run.run_id)}
                  >
                    {shown === run.run_id ? "Hide papers" : "Show papers"}
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {shown && <RunRecords slug={slug} runId={shown} onOpen={onOpen} />}
      <Identified counts={counts} />
    </>
  );
}

/** How many records were identified, naming a merged plan whose file is missing; nothing when the
 * view gave no counts. */
function Identified({ counts }: { counts: Identification | null }) {
  if (!counts) return null;
  return (
    <p className="hint" data-testid="identification">
      {counts.records_from_databases} records from databases and {counts.records_from_uploads} uploaded;{" "}
      {counts.duplicates_removed} duplicates removed; {counts.records_after_duplicates_removed} left.
      {missingPlans(counts)}
    </p>
  );
}

/** A clause naming the merged query plans whose file is missing (their records are counted from
 * the log, but the queries cannot be shown); empty when none is, or on an older server (#308). */
export function missingPlans(counts: { missing_plans?: unknown }): string {
  const missing = Array.isArray(counts.missing_plans) ? counts.missing_plans.filter((v) => typeof v === "number") : [];
  if (missing.length === 0) return "";
  const versions = missing.map((v) => `v${v}`).join(", ");
  return missing.length === 1
    ? ` The file of query plan ${versions} is missing: its records are counted, but its queries cannot be shown.`
    : ` The files of query plans ${versions} are missing: their records are counted, but their queries cannot be shown.`;
}

/** The records one search run returned, as the database gave them (before they are merged). */
function RunRecords({ slug, runId, onOpen }: { slug: string; runId: string; onOpen: OpenPaper }) {
  const [records, setRecords] = useState<Paper[] | null>(null);
  const [database, setDatabase] = useState("");
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    api
      .searchRun(slug, runId)
      .then((run) => {
        if (!current) return;
        setRecords(run.records);
        setDatabase(run.database);
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, runId]);
  if (error) return <p className="error">{error}</p>;
  if (records === null) return <p className="quiet">Loading the papers…</p>;
  return (
    <div className="run-records">
      <h3>
        {connectorLabel(database)}: {records.length} {records.length === 1 ? "paper" : "papers"}
      </h3>
      <ul className="candidates">
        {records.map((record) => (
          <li key={record.id}>
            <PaperLink paper={record} onOpen={() => onOpen(record, false)} />
            <span className="hint">{[record.year, record.venue].filter(Boolean).join(" · ")}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ---- snowball -----------------------------------------------------------------------------------

function SnowballStep({ slug, named, status, draft, running, start, onOpen }: StepProps) {
  const snowball = (draft?.draft ?? null) as SnowballDraft | null;
  const state = status.status;
  if (running) return <Working text="Looking up references and citations, then selecting…" />;
  if (state === "drafting") {
    return (
      <Unfinished
        what="The citation lookup"
        action="Resume the citation lookup"
        disabled={!named}
        onRun={() => void start(() => api.run(slug, "gather.snowball"))}
      />
    );
  }
  if (state === "awaiting_review" && !snowball) {
    return (
      <div className="step-body">
        <p>The selection could not be read as a structured draft. Its text is below; approve it or send it back.</p>
        <RawDraft draft={draft} />
      </div>
    );
  }
  if (state === "awaiting_review" && snowball) {
    return (
      <div className="step-body">
        <p>
          The agent proposes {snowball.selected.length} of {snowball.candidates.length} candidates. Approving adds
          them to the library; send back with a note to change the selection.
        </p>
        <SnowballView draft={snowball} onOpen={onOpen} />
      </div>
    );
  }
  return (
    <div className="step-body">
      <p>
        Literate looks up the references and the citing papers of every paper in the library, then the agent
        selects the ones that fit the protocol.
      </p>
      <Instruction
        label="Instructions for the snowball agent"
        action={snowball ? "Look up citations again" : "Look up citations"}
        disabled={!named}
        onRun={(request) => void start(() => api.run(slug, "gather.snowball", request))}
      />
    </div>
  );
}

function SnowballView({ draft, onOpen }: { draft: SnowballDraft; onOpen: OpenPaper }) {
  const reasons = new Map(draft.selected.map((s) => [s.id, s.reason]));
  const chosen = draft.candidates.filter((c) => reasons.has(c.id));
  const others = draft.candidates.filter((c) => !reasons.has(c.id));
  const counts = draft.lookup_counts;
  return (
    <div className="snowball">
      <p className="hint">
        {counts.ok + counts.failed + counts.skipped} lookups: {counts.ok} answered, {counts.failed} failed,{" "}
        {counts.skipped} skipped.
      </p>
      {draft.lookup_problems.length > 0 && (
        <ul className="problems">
          {draft.lookup_problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}
      <h3>Proposed for the library</h3>
      {chosen.length === 0 ? (
        <p className="quiet">None.</p>
      ) : (
        <ul className="candidates">
          {chosen.map((c) => (
            <li key={c.id}>
              <Candidate candidate={c} onOpen={onOpen} />
              <p className="reason">{reasons.get(c.id)}</p>
            </li>
          ))}
        </ul>
      )}
      {others.length > 0 && (
        <details className="source">
          <summary>
            {others.length} other {others.length === 1 ? "candidate" : "candidates"}
          </summary>
          <ul className="candidates">
            {others.map((c) => (
              <li key={c.id}>
                <Candidate candidate={c} onOpen={onOpen} />
              </li>
            ))}
          </ul>
        </details>
      )}
      {draft.notes && <p className="doc-note">{draft.notes}</p>}
    </div>
  );
}

function Candidate({ candidate, onOpen }: { candidate: SnowballDraft["candidates"][number]; onOpen: OpenPaper }) {
  const via = candidate.found_by[0];
  const paper: Paper = { ...candidate, source: via?.database };
  return (
    <>
      <PaperLink paper={paper} onOpen={() => onOpen(paper, false)} />
      <span className="hint">
        {[candidate.year, candidate.venue].filter(Boolean).join(" · ")}
        {via ? ` · ${via.direction === "references" ? "cited by" : "cites"} ${via.seed} (${connectorLabel(via.database)})` : ""}
      </span>
    </>
  );
}
