// The Gather stage (SPEC §3.8): upload the person's PDFs, search the databases with queries the
// person approves, then follow citations. Each step's run is a background job on the server; the
// page polls it and reloads when it ends. Approve and Send back stay in the decision dock.
import { useEffect, useRef, useState } from "react";
import {
  api,
  type Draft,
  type Identification,
  type LibraryPaper,
  type Paper,
  type ProjectStatus,
  type QueryPlan,
  type SearchRunRow,
  type ServerConfig,
  type SnowballDraft,
  type UploadResult,
} from "./api";
import PaperViewer, { origin } from "./PaperViewer";
import { connectorLabel, useReviewConfig } from "./reviewConfig";
import { stageIndex } from "./stages";

const POLL_MS = 1000;
const POLL_FAILURES = 5;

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
}

const STEPS = [
  { id: "gather.upload", title: "Upload", about: "Your own PDFs. They are also the seed papers the searches are checked against." },
  { id: "gather.search", title: "Search", about: "A query for each database, built from the protocol. You approve the queries, then the results." },
  { id: "gather.snowball", title: "Snowball", about: "References and citing papers of the library. The agent proposes, you approve what comes in." },
] as const;

export default function GatherPage({ slug, person, status, draft, onChanged, onConfigure }: Props) {
  const current = status.checkpoint;
  // past gather (filter onwards) every step is done; before it (scoping) every step is ahead
  const at = current.startsWith("gather.")
    ? STEPS.findIndex((s) => s.id === current)
    : stageIndex(current) > stageIndex("gather.upload")
      ? STEPS.length
      : -1;
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [viewing, setViewing] = useState<{ paper: Paper; inLibrary: boolean } | null>(null);
  const named = person.trim() !== "";
  const onOpen = (paper: Paper, inLibrary: boolean) => setViewing({ paper, inLibrary });

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  async function start(run: () => Promise<{ job_id: string }>) {
    setError(null);
    try {
      setJobId((await run()).job_id);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const props = { slug, person, named, status, draft, running: jobId !== null, start, onChanged, setError, onOpen };
  return (
    <div className="gather-page">
      <Databases onConfigure={onConfigure} slug={slug} />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <ol className="gather">
        {STEPS.map((step, index) => {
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
                {state === "current" && step.id === "gather.upload" && <UploadStep {...props} />}
                {state === "current" && step.id === "gather.search" && <SearchStep {...props} />}
                {state === "current" && step.id === "gather.snowball" && <SnowballStep {...props} />}
              </div>
            </li>
          );
        })}
      </ol>
      <LibrarySection slug={slug} papers={status.papers} onOpen={onOpen} />
      {viewing && (
        <PaperViewer
          key={viewing.paper.id}
          slug={slug}
          paper={viewing.paper}
          inLibrary={viewing.inLibrary}
          onClose={() => setViewing(null)}
        />
      )}
    </div>
  );
}

/** Every paper in the library, wherever it came from, each one opening the viewer. */
function LibrarySection({ slug, papers: count, onOpen }: { slug: string; papers: number; onOpen: OpenPaper }) {
  const [open, setOpen] = useState(false);
  const [papers, setPapers] = useState<Paper[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let current = true;
    api
      .papers(slug)
      .then((loaded) => {
        if (!current) return;
        setPapers(loaded.papers);
        setError(null);
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, open, count]);
  return (
    <details className="source library" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>
        The library: {count} {count === 1 ? "paper" : "papers"}
      </summary>
      {error && <p className="error">{error}</p>}
      {papers === null ? (
        open && !error && <p className="quiet">Loading…</p>
      ) : papers.length === 0 ? (
        <p className="quiet">No papers in the library yet.</p>
      ) : (
        <table className="data">
          <thead>
            <tr>
              <th scope="col">Title</th>
              <th scope="col">Year</th>
              <th scope="col">From</th>
              <th scope="col">PDF</th>
            </tr>
          </thead>
          <tbody>
            {papers.map((paper) => (
              <tr key={paper.id}>
                <td>
                  <PaperLink paper={paper} onOpen={() => onOpen(paper, true)} />
                </td>
                <td>{paper.year ?? "—"}</td>
                <td>{origin(paper) ?? "—"}</td>
                <td>{paper.has_pdf ? "Yes" : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </details>
  );
}

type OpenPaper = (paper: Paper, inLibrary: boolean) => void;

function PaperLink({ paper, onOpen }: { paper: Paper; onOpen: () => void }) {
  return (
    <button type="button" className="link paper-link" onClick={onOpen}>
      {paper.title || paper.id}
    </button>
  );
}

interface StepProps {
  slug: string;
  person: string;
  named: boolean;
  status: ProjectStatus;
  draft: Draft | null;
  running: boolean;
  start: (run: () => Promise<{ job_id: string }>) => Promise<void>;
  onChanged: () => void;
  setError: (message: string | null) => void;
  onOpen: OpenPaper;
}

/** Poll a job until it ends; ``done`` gets the failure message, or null when it went well. */
function useJob(slug: string, jobId: string | null, done: (message: string | null) => void) {
  const finish = useRef(done);
  useEffect(() => {
    finish.current = done;
  });
  useEffect(() => {
    if (jobId === null) return;
    let failures = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = () => {
      api
        .job(slug, jobId)
        .then((job) => {
          failures = 0;
          if (stopped) return;
          if (job.state === "running") {
            timer = setTimeout(poll, POLL_MS);
            return;
          }
          const result = job.result;
          if (job.state === "failed") finish.current(job.error ?? "the run failed");
          else if (result && result.ok === false) finish.current(`The run stopped: ${result.reason ?? result.stop_reason}`);
          else finish.current(null);
        })
        .catch((err: Error) => {
          if (stopped) return;
          failures += 1; // a network blip must not lose a run that is still going
          if (failures < POLL_FAILURES) timer = setTimeout(poll, POLL_MS);
          else finish.current(`Lost track of the run: ${err.message}`);
        });
    };
    timer = setTimeout(poll, POLL_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [slug, jobId]);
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

function Working({ text }: { text: string }) {
  return (
    <p className="working" role="status">
      <span className="spinner" aria-hidden="true" /> {text}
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

function UploadStep({ slug, person, named, status, draft, onChanged, setError, onOpen }: StepProps) {
  const [progress, setProgress] = useState<string | null>(null);
  const [results, setResults] = useState<UploadResult["items"]>([]);
  const input = useRef<HTMLInputElement>(null);
  const papers = (Array.isArray(draft?.papers) ? draft.papers : []) as LibraryPaper[];
  const awaiting = status.status === "awaiting_review";

  async function upload(files: File[]) {
    setError(null);
    setResults([]);
    const done: UploadResult["items"] = [];
    try {
      for (const [index, file] of files.entries()) {
        setProgress(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        try {
          const result = await api.upload(slug, file, person.trim());
          done.push(...result.items);
        } catch (err) {
          done.push({ file: file.name, ok: false, paper_id: null, title: null, duplicate: false, error: (err as Error).message });
        }
        setResults([...done]);
      }
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
      onChanged();
    }
  }

  return (
    <div className="step-body">
      {awaiting ? (
        <p>
          The library is ready for your check. Approve it below to move on to the database searches, or send it
          back to add more papers.
        </p>
      ) : (
        <>
          <p>Add the PDFs you already have. Text is read page by page, so answers can cite pages later.</p>
          <label className={`file-drop${named && progress === null ? "" : " disabled"}`}>
            <input
              ref={input}
              type="file"
              accept="application/pdf,.pdf"
              multiple
              aria-label="PDF files"
              disabled={!named || progress !== null}
              onChange={(e) => {
                const files = [...(e.target.files ?? [])];
                if (files.length > 0) void upload(files);
              }}
            />
            <span>{named ? "Choose PDFs to upload" : "Enter your name above to upload"}</span>
          </label>
        </>
      )}
      {progress && <Working text={progress} />}
      {results.length > 0 && (
        <ul className="upload-results" aria-label="Upload results">
          {results.map((item) => (
            <li key={item.file} className={item.ok ? "ok" : "failed"}>
              <span aria-hidden="true">{item.ok ? "✓" : "✗"}</span> {item.file}
              {item.ok
                ? item.duplicate
                  ? ` · already in the library as ${item.paper_id}`
                  : ` · ${item.title ?? item.paper_id}`
                : ` · ${item.error}`}
            </li>
          ))}
        </ul>
      )}
      <Library papers={papers} onOpen={onOpen} />
    </div>
  );
}

function Library({ papers, onOpen }: { papers: LibraryPaper[]; onOpen: OpenPaper }) {
  if (papers.length === 0) return <p className="quiet">No papers in the library yet.</p>;
  return (
    <table className="data">
      <caption>
        Library: {papers.length} {papers.length === 1 ? "paper" : "papers"}
      </caption>
      <thead>
        <tr>
          <th scope="col">Title</th>
          <th scope="col">Year</th>
          <th scope="col">Pages</th>
        </tr>
      </thead>
      <tbody>
        {papers.map((paper) => (
          <tr key={paper.id}>
            <td>
              <PaperLink paper={paper} onOpen={() => onOpen(paper, true)} />
            </td>
            <td>{paper.year ?? "—"}</td>
            <td>{paper.pages ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ---- search -------------------------------------------------------------------------------------

function SearchStep({ slug, named, status, draft, running, start, onOpen }: StepProps) {
  const plan = (draft?.plan ?? null) as QueryPlan | null;
  const approvedBy = typeof draft?.queries_approved_by === "string" ? draft.queries_approved_by : null;
  const runs = (Array.isArray(draft?.runs) ? draft.runs : []) as SearchRunRow[];
  const counts = (draft?.identification ?? null) as Identification | null;
  const state = status.status;

  if (running) return <Working text={approvedBy ? "Running the approved queries…" : "The agent is drafting and pilot-testing the queries…"} />;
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
          Check the queries. <strong>Approve queries</strong> below runs them on each database; send them back
          with a note to have the agent revise them.
        </p>
        {plan ? <PlanView plan={plan} /> : <RawDraft draft={draft} />}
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
        {runs.length > 0 && <RunsTable slug={slug} runs={runs} counts={counts} onOpen={onOpen} />}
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
      {plan && (
        <details className="source">
          <summary>The previous plan (v{String(draft?.version ?? "")})</summary>
          <PlanView plan={plan} />
        </details>
      )}
    </div>
  );
}

function PlanView({ plan }: { plan: QueryPlan }) {
  return (
    <div className="plan">
      <h3>Concepts</h3>
      <ul className="concepts">
        {plan.concepts.map((concept) => (
          <li key={concept.name}>
            <strong>{concept.name}</strong>: {concept.terms.join(" · ")}
          </li>
        ))}
      </ul>
      <h3>Queries</h3>
      <ul className="queries">
        {plan.queries.map((q) => (
          <li key={q.database}>
            <div className="query-head">
              <strong>{connectorLabel(q.database)}</strong>
              {q.check && <PilotLine check={q.check} />}
            </div>
            <code className="query">{q.query}</code>
            {q.rationale && <p className="hint">{q.rationale}</p>}
          </li>
        ))}
      </ul>
      {plan.recall !== null && (
        <p className="hint">
          Seed papers found by the pilot searches: {Math.round(plan.recall * 100)}%
          {plan.missed_seeds.length > 0 ? ` (missed: ${plan.missed_seeds.join(", ")})` : ""}
        </p>
      )}
      {plan.notes && <p className="doc-note">{plan.notes}</p>}
    </div>
  );
}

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
      {counts && (
        <p className="hint" data-testid="identification">
          {counts.records_from_databases} records from databases and {counts.records_from_uploads} uploaded;{" "}
          {counts.duplicates_removed} duplicates removed; {counts.records_after_duplicates_removed} left.
        </p>
      )}
    </>
  );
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
