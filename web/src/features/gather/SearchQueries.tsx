// Query help on the Gather page (#958, SPEC §3.8): the query agent drafts one query for each database
// the person picks, in that database's syntax, for the person to run there. No database is called
// here. It is optional: nothing about it stops the library from being approved.
import { useContext, useState } from "react";
import { api, type HelpDatabase, type QueryPlan } from "../../api";
import { Held, READ_ONLY, Refused, useCanAct, useRunWait } from "../../access";
import { useLoad } from "../../data/useLoad";
import { useJob } from "../../useJob";
import { Working } from "../../PaperUpload";
import { PlanView } from "./PlanView";
import type { SearchToImport } from "./ImportExport";

const MAX_REQUEST = 4000; // api/query_help.py DraftQueries.request

interface Props {
  slug: string;
  person: string;
  /** Where the review is: whether queries can be drafted follows it (go back, or someone's approval). */
  checkpoint: string;
  /** The draft running on the server, also one started before this page was opened. */
  drafting?: string | null;
  /** A run started or ended: the review's status, with its running job, is read again. */
  onChanged: () => void;
  /** Take a query to the import form; absent when imports are not taken now. */
  onImport?: (search: SearchToImport) => void;
}

export default function SearchQueries({ slug, person, checkpoint, drafting = null, onChanged, onImport }: Props) {
  const held = useContext(Held); // a running job: the server refuses a draft until it ends
  const wait = useRunWait(); // that, or no model connection to run on (#995)
  const refused = useContext(Refused);
  // read again when the review moves and when a job ends
  const help = useLoad(`query-help:${slug}`, () => api.queryHelp(slug), { revision: `${checkpoint}:${held ?? ""}` });
  const [picked, setPicked] = useState<string[] | null>(null); // null: the saved plan's picks
  const [request, setRequest] = useState("");
  const [starting, setStarting] = useState(false);
  const [job, setJob] = useState<{ id: string; mine: boolean } | null>(null);
  const [followed, setFollowed] = useState<string | null>(null); // the last run taken up
  const [failed, setFailed] = useState<string | null>(null);
  const named = useCanAct(person);
  const error = failed ?? help.error;

  // take up a run this page did not start, so its end, and why it failed, are shown here too
  if (drafting !== null && drafting !== followed) {
    setFollowed(drafting);
    setJob({ id: drafting, mine: false });
    setFailed(null);
  }

  useJob(slug, job?.id ?? null, (message) => {
    setJob(null);
    setFailed(message);
    if (message === null && job?.mine) {
      setPicked(null);
      setRequest("");
    }
    help.reload();
    onChanged();
  });

  const view = help.data;
  const saved = view?.plan ?? null;
  // past Upload with nothing drafted there is nothing to show and nothing to do
  if (view === null ? error === null : saved === null && !view.can_write) return null;

  const databases = view?.databases ?? [];
  const label = (id: string) => databases.find((d) => d.id === id)?.label ?? id;
  const picks = picked ?? saved?.plan.databases ?? [];

  async function draft() {
    setFailed(null);
    setStarting(true); // one click, one run: each run spends budget and writes a version
    try {
      const chosen = databases.filter((d) => picks.includes(d.id)).map((d) => d.id);
      const { job_id: id } = await api.draftQueries(slug, chosen, request.trim());
      setFollowed(id);
      setJob({ id, mine: true });
      onChanged();
    } catch (err) {
      setFailed((err as Error).message);
      refused(err); // the review moved on, or another job started: read where it is
    } finally {
      setStarting(false);
    }
  }

  const form = view?.can_write && (
    <div className="query-help-form">
      <fieldset>
        <legend>Databases you will search</legend>
        {databases.map((d) => (
          <label key={d.id}>
            <input
              type="checkbox"
              checked={picks.includes(d.id)}
              onChange={(e) => setPicked(e.target.checked ? [...picks, d.id] : picks.filter((id) => id !== d.id))}
            />{" "}
            {d.label}
          </label>
        ))}
      </fieldset>
      <label className="field">
        {saved ? "What should change (optional)" : "Anything the agent should know (optional)"}
        <textarea rows={2} maxLength={MAX_REQUEST} value={request} onChange={(e) => setRequest(e.target.value)} />
      </label>
      <button
        type="button"
        className={saved ? "secondary" : undefined}
        disabled={!named || starting || wait !== null || picks.length === 0}
        onClick={() => void draft()}
      >
        {saved ? "Revise the queries" : "Draft the queries"}
      </button>
      {!named ? (
        <p className="hint">{READ_ONLY}</p>
      ) : held !== null ? (
        <p className="hint">{held} You can ask for queries once it has finished.</p>
      ) : wait !== null ? (
        <p className="hint">{wait}</p>
      ) : (
        picks.length === 0 && <p className="hint">Pick at least one database.</p>
      )}
    </div>
  );

  return (
    <section className="blind-check query-help" aria-label="Search queries">
      <h2>Search queries</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {job !== null ? (
        <Working text="The agent is writing a query for each database… The run goes on if you leave this page." />
      ) : (
        saved === null && (
          <>
            {view && (
              <p className="quiet">
                The agent writes a query for each database you pick, from your protocol. You run them yourself. This is
                optional.
              </p>
            )}
            {form}
          </>
        )
      )}
      {view && saved && (
        <>
          <p className="quiet">{view.not_run_here}</p>
          <PlanView
            plan={saved.plan}
            label={label}
            about={(query, name) => (
              <AboutQuery key={query.query} query={query} name={name} database={databases.find((d) => d.id === query.database)} onImport={onImport} />
            )}
          />
          {job === null && form && (
            <details className="source">
              <summary>Change the databases or ask for a revision</summary>
              {form}
            </details>
          )}
        </>
      )}
    </section>
  );
}

/** Under a query: copy it, how its database reads it and gives its results, and on to the import. */
function AboutQuery({
  query,
  name,
  database,
  onImport,
}: {
  query: QueryPlan["queries"][number];
  name: string;
  database: HelpDatabase | undefined;
  onImport?: (search: SearchToImport) => void;
}) {
  const [copied, setCopied] = useState<string | null>(null);

  async function copy() {
    try {
      await navigator.clipboard.writeText(query.query); // absent on a page not served over https
      setCopied("Copied.");
    } catch {
      setCopied("The browser did not allow copying. Select the query and copy it yourself.");
    }
  }

  return (
    <>
      <div className="actions">
        <button type="button" className="secondary small" aria-label={`Copy the ${name}`} onClick={() => void copy()}>
          Copy
        </button>
        {onImport && (
          <button
            type="button"
            className="secondary small"
            aria-label={`Import results of the ${name}`}
            onClick={() => onImport({ source: database?.label ?? query.database, query: query.query })}
          >
            Import results
          </button>
        )}
        <span className="hint" role="status">
          {copied}
        </span>
      </div>
      {database && (
        <>
          <p className="hint">
            <strong>Getting the results out:</strong> {database.export}
          </p>
          <details className="source">
            <summary>How {database.label} reads a query</summary>
            <p className="hint">{database.syntax}</p>
            <ul className="hint">
              {database.fields.map((field) => (
                <li key={field}>{field}</li>
              ))}
            </ul>
          </details>
        </>
      )}
    </>
  );
}
