// The Gather stage (SPEC §3.8): upload the person's PDFs, search the databases with queries the
// person approves, then follow citations. Each step's run is a background job on the server; the
// page polls it and reloads when it ends. Approve and Send back stay in the decision dock.
// While the server's searching is switched off (H2-16), Gather is the Upload step alone: a bar with
// the one decision (move on to screening, or go back) above the library as a full-width table.
import { Held, useCanAct, useRunWait } from "../../access";
import { useContext, useEffect, useState } from "react";
import {
  api,
  type Draft,
  type Identification,
  type Paper,
  type ProjectStatus,
  type QueryPlan,
  type SearchRunRow,
  type ServerConfig,
  type SnowballDraft,
} from "../../api";
import { loadServerConfig } from "../../data/serverConfig";
import { useLoad } from "../../data/useLoad";
import GoBack from "../../GoBack";
import ImportExport, { type SearchToImport } from "./ImportExport";
import PaperViewer from "../../PaperViewer";
import { LibraryPanel, LibraryWorkspace, PaperLink, Working, type OpenPaper } from "../../PaperUpload";
import GapAnalysis from "./GapAnalysis";
import { editsOpen, NO_EDITS, type PlanDraft, PlanView } from "./PlanView";
import LibraryMetadata from "./LibraryMetadata";
import SearchQueries from "./SearchQueries";
import { connectorLabel, useReviewConfig } from "../../reviewConfig";
import { useJob } from "../../useJob";
import { searchOn, stageIndex } from "../../stages";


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
  const [toImport, setToImport] = useState<SearchToImport | null>(null); // a query whose results come next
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

  const queries = (
    <SearchQueries
      slug={slug}
      person={person}
      checkpoint={status.checkpoint}
      drafting={status.job?.name === "draft queries" ? status.job.job_id : null}
      onChanged={onChanged}
      onImport={current === "gather.upload" ? setToImport : undefined}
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
        {queries}
        <ImportExport
          search={toImport}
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
          {queries}
          <ImportExport
            search={toImport}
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
  // the server's connectors, for their names; if they cannot be read the line below just says less.
  // The page's one request for the server's config, shared with the rest of the page (#197)
  const connectors = useLoad("config", loadServerConfig);
  const server: ServerConfig | null = Array.isArray(connectors.data?.connectors) ? connectors.data : null;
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
  const reason = useRunWait(); // it resumes an agent run (#995)
  return (
    <div className="step-body">
      <p>
        {what} has not finished. It may still be running from the terminal or another tab; if it stopped, resume
        it here and it picks up where it stopped.
      </p>
      <button type="button" disabled={disabled} title={reason ?? undefined} onClick={onRun}>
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
  const reason = useRunWait(); // it starts an agent run (#995)
  return (
    <div className="run-row">
      <input
        aria-label={label}
        placeholder="Optional: anything the agent should know"
        value={request}
        onChange={(e) => setRequest(e.target.value)}
      />
      <button type="button" disabled={disabled} title={reason ?? undefined} onClick={() => onRun(request)}>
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
  const held = useContext(Held); // a running job: the server refuses the approval until it ends
  const runWait = useRunWait(); // with search on, the approval starts the query agent (#995)
  const wait = search ? runWait : held;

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
        {held && !advancing ? (
          <>{held} You can go on once it has finished.</>
        ) : search && papers === 0 ? (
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
      <button type="button" disabled={!named || advancing || wait !== null} title={wait ?? undefined} onClick={() => void next()}>
        {search ? "Next: search the databases" : "Next: screen the papers"} <span aria-hidden="true">→</span>
      </button>
    </div>
  );
}

// ---- search -------------------------------------------------------------------------------------

function SearchStep({ slug, person, named, status, draft, running, jobLabel, start, onOpen, onUnsaved }: StepProps) {
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const runOff = !named || runWait !== null;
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
        disabled={runOff}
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
        <button type="button" disabled={runOff} title={runWait ?? undefined} onClick={() => void start(() => api.run(slug, "gather.search"))}>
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
        disabled={runOff}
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
      <div className="wide-table">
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
      </div>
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
  const run = useLoad(`search-run:${slug}:${runId}`, () => api.searchRun(slug, runId));
  const records = run.data?.records ?? null;
  const database = run.data?.database ?? "";
  const error = run.error;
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
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const runOff = !named || runWait !== null;
  const snowball = (draft?.draft ?? null) as SnowballDraft | null;
  const state = status.status;
  if (running) return <Working text="Looking up references and citations, then selecting…" />;
  if (state === "drafting") {
    return (
      <Unfinished
        what="The citation lookup"
        action="Resume the citation lookup"
        disabled={runOff}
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
        disabled={runOff}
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
