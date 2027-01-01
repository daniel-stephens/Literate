// Query help on the Gather page (#958, SPEC §3.8): the query agent drafts one query for each database
// the person picks, in that database's syntax, for the person to run there. No database is called
// here. It is optional: nothing about it stops the library from being approved.
import { useContext, useState } from "react";
import { api, type HelpDatabase, type PlanEdit, type QueryHelp, type QueryPlan } from "../../api";
import { Held, READ_ONLY, Refused, useCanAct, useRunWait } from "../../access";
import { useLoad } from "../../data/useLoad";
import { useJob } from "../../useJob";
import { Working } from "../../PaperUpload";
import { editsOpen, movedEdits, NO_EDITS, type PlanDraft, PlanView } from "./PlanView";
import type { SearchToImport } from "./ImportExport";

const MAX_REQUEST = 4000; // api/query_help.py DraftQueries.request

const PAST_UPLOAD = "The review has moved on from Upload, so the queries can only be read. Go back to Upload to save your changes, or cancel them.";

type Saved = NonNullable<QueryHelp["plan"]>;
type PlannedQuery = QueryPlan["queries"][number];
/** The person's open edits, and the version of the plan they were made on. */
interface Edits {
  base: Saved;
  draft: PlanDraft;
}
// kept while the person is on another page: typed queries are not lost by leaving Gather
const kept = new Map<string, Edits>();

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
  // the answer shown when this page's last run ended: it may predate that run (#1014 R1-1)
  const [endedOn, setEndedOn] = useState<QueryHelp | null | undefined>(undefined);
  const [saving, setSaving] = useState(false);
  const [mine, setMine] = useState<Saved | null>(null); // what this page saved, until it is read again
  const [edits, setEditsHere] = useState<Edits | null>(() => kept.get(`${slug}:${person}`) ?? null);
  const [stays, setStays] = useState<string[]>([]); // databases whose removed query came back reworded
  const setEdits = (next: Edits | null) => {
    if (next === null) kept.delete(`${slug}:${person}`);
    else kept.set(`${slug}:${person}`, next);
    setEditsHere(next);
  };
  const named = useCanAct(person);
  // the latest draft's failure, also one that ended while this page was closed (#1003): only while
  // no draft runs, since a queued one has not cleared it on the server yet, and not from an answer
  // read before a run this page followed had ended
  const current = job === null && help.data !== endedOn ? help.data : null;
  const lastFailure = current?.last_failure ? `The last draft failed: ${current.last_failure}` : null;
  const error = failed ?? help.error ?? lastFailure;

  // take up a run this page did not start, so its end, and why it failed, are shown here too
  if (drafting !== null && drafting !== followed) {
    setFollowed(drafting);
    setJob({ id: drafting, mine: false });
    setFailed(null);
  }

  useJob(slug, job?.id ?? null, (message) => {
    setJob(null);
    setFailed(message);
    setEndedOn(help.data);
    if (message === null && job?.mine) {
      setPicked(null);
      setRequest("");
    }
    help.reload();
    onChanged();
  });

  const view = help.data;
  const read = view?.plan ?? null;
  const saved = mine !== null && mine.version > (read?.version ?? 0) ? mine : read;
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

  // edits are shown on the version they were made on, also when there is a newer one
  const shown = edits?.base ?? saved;
  const newer = edits !== null && saved !== null && saved.version > edits.base.version ? saved : null;
  const sameKeywords = newer === null || JSON.stringify(newer.plan.concepts) === JSON.stringify(edits?.base.plan.concepts);

  async function save(changes: PlanEdit) {
    if (edits === null) return;
    setFailed(null);
    setSaving(true);
    try {
      setMine(await api.saveQueries(slug, person.trim(), edits.base.version, changes));
      setEdits(null);
      setStays([]);
    } catch (err) {
      setFailed((err as Error).message);
      refused(err);
    } finally {
      setSaving(false);
      help.reload(); // after a refusal it may show a newer version
    }
  }

  /** Record what running ``query`` on its database's site gave (#1047), saved at once. */
  async function record(query: PlannedQuery, retrieved: number | null, searchedOn: string | null): Promise<boolean> {
    if (saved === null) return false;
    setFailed(null);
    setSaving(true);
    try {
      const result = { database: query.database, query: query.query, retrieved, searched_on: searchedOn };
      setMine(await api.saveQueries(slug, person.trim(), saved.version, { queries: [], remove: [], results: [result] }));
      return true;
    } catch (err) {
      setFailed((err as Error).message);
      refused(err);
      return false;
    } finally {
      setSaving(false);
      help.reload();
    }
  }
  // why a result cannot be recorded now: nothing while it can
  const recordWait = !view?.can_write
    ? null
    : !named
      ? READ_ONLY
      : saving
        ? "Saving…"
        : held !== null
          ? `${held} You can record results once it has finished.`
          : edits !== null
            ? "Save or cancel your changes to the queries first."
            : null;
  const retrievedInAll = (saved?.plan.queries ?? []).reduce((sum, q) => sum + (q.retrieved ?? 0), 0);
  const recordedOn = new Set((saved?.plan.queries ?? []).filter((q) => q.retrieved != null).map((q) => q.database)).size;

  const move = (to: Saved) => {
    if (edits === null) return;
    const { draft, kept: stillThere } = movedEdits(edits.draft, edits.base.plan, to.plan);
    setFailed(null);
    setStays(stillThere);
    setEdits(editsOpen(draft) ? { base: to, draft } : null);
  };

  // why the open edits cannot be saved now
  const saveWait = !view?.can_write
    ? PAST_UPLOAD
    : saving
      ? "Saving…"
      : held !== null
        ? `${held} You can save once it has finished.`
        : newer
          ? "Move your changes to the newer version first."
          : null;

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
        disabled={!named || starting || edits !== null || wait !== null || picks.length === 0}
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
      ) : edits !== null ? (
        <p className="hint">Save or cancel your changes to the queries first.</p>
      ) : (
        picks.length === 0 && <p className="hint">Pick at least one database.</p>
      )}
    </div>
  );

  return (
    <section className="blind-check query-help" aria-label="Search queries">
      <h2>Search queries</h2>
      {error && !newer && (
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
      {newer && (
        <div className="notice" role="status">
          <p>
            Version {newer.version} of the queries was saved while you were editing version {edits?.base.version}
            {newer.plan.by && ` (by ${newer.plan.by === "query-agent" ? "the agent" : newer.plan.by})`}. Your changes are kept
            here, and are not saved yet.
            {edits?.draft.concepts && !sameKeywords && " It has other keywords too: saving yours replaces them."}
          </p>
          <button type="button" className="secondary small" disabled={saving} onClick={() => move(newer)}>
            Move my changes to version {newer.version}
          </button>
        </div>
      )}
      {stays.length > 0 && (
        <div className="notice" role="status">
          <p>
            You removed a query for {stays.map(label).join(" and ")} that was changed in the meantime, so it is still here. Remove
            it again if you do not want it.
          </p>
          <button type="button" className="secondary small" onClick={() => setStays([])}>
            Dismiss
          </button>
        </div>
      )}
      {view && saved && shown && (
        <>
          <p className="quiet">{view.not_run_here}</p>
          {recordedOn > 0 && (
            <p className="hint" role="status">
              Records retrieved in all: <strong>{retrievedInAll.toLocaleString()}</strong> from {recordedOn}{" "}
              {recordedOn === 1 ? "database" : "databases"}.
            </p>
          )}
          <PlanView
            plan={shown.plan}
            edit={
              view.can_write || edits !== null
                ? {
                    named,
                    saving,
                    databases,
                    wait: saveWait,
                    draft: edits?.draft ?? NO_EDITS,
                    setDraft: (draft) => {
                      setStays([]); // said once: the person has gone on
                      if (editsOpen(draft)) return setEdits({ base: shown, draft });
                      setEdits(null); // cancelled, or the last edit taken back
                      setFailed(null);
                    },
                    save,
                  }
                : undefined
            }
            label={label}
            about={(query, name) => (
              <AboutQuery
                key={query.query}
                query={query}
                name={name}
                database={databases.find((d) => d.id === query.database)}
                onImport={onImport}
                record={view.can_write ? (retrieved, on) => record(query, retrieved, on) : undefined}
                recordWait={recordWait}
              />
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
  record,
  recordWait = null,
}: {
  query: PlannedQuery;
  name: string;
  database: HelpDatabase | undefined;
  onImport?: (search: SearchToImport) => void;
  /** Save what running the query gave; absent where results cannot be recorded (past Upload). */
  record?: (retrieved: number | null, searchedOn: string | null) => Promise<boolean>;
  /** Why recording is not possible now, or null. */
  recordWait?: string | null;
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
      {/* keyed on what is saved: a result someone else recorded resets the fields (#1048 R1-6) */}
      <QueryResult key={`${query.retrieved ?? ""}:${query.searched_on ?? ""}`} query={query} name={name} record={record} wait={recordWait} />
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

/** Today as YYYY-MM-DD in the person's own time zone. */
function today(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

/** What running the query on its database's site gave (#1047): the records it returned and when,
 * as the person records them; shown to everyone, recorded at Upload. */
function QueryResult({
  query,
  name,
  record,
  wait,
}: {
  query: PlannedQuery;
  name: string;
  record?: (retrieved: number | null, searchedOn: string | null) => Promise<boolean>;
  wait: string | null;
}) {
  const saved = query.retrieved ?? null;
  const [count, setCount] = useState(saved === null ? "" : String(saved));
  // today only for a new result: a result saved without a date keeps none until one is given (#1051)
  const [on, setOn] = useState(saved === null ? today() : (query.searched_on ?? ""));
  const number = count.trim() === "" ? null : Number(count);
  const valid = number === null || (Number.isInteger(number) && number >= 0);
  const changed = number !== saved || (number !== null && (on || null) !== (query.searched_on ?? null));
  const recorded =
    saved !== null ? (
      <p className="hint">
        <strong>{saved.toLocaleString()}</strong> {saved === 1 ? "record" : "records"} retrieved
        {query.searched_on ? ` on ${query.searched_on}` : ""}
        {query.recorded_by ? `, recorded by ${query.recorded_by}` : ""}.
      </p>
    ) : null;
  if (!record) return recorded;
  return (
    <div className="query-result">
      <label>
        <span>Records retrieved</span>
        <input
          type="number"
          min={0}
          step={1}
          inputMode="numeric"
          aria-label={`Records retrieved by the ${name}`}
          value={count}
          onChange={(e) => setCount(e.target.value)}
        />
      </label>
      <label>
        <span>Searched on</span>
        <input type="date" aria-label={`Date the ${name} was run`} value={on} max={today()} onChange={(e) => setOn(e.target.value)} />
      </label>
      <button
        type="button"
        className="secondary small"
        disabled={wait !== null || !valid || !changed}
        onClick={() => void record(number, number === null ? null : on || null)}
      >
        {saved === null ? "Record" : number === null ? "Clear" : "Update"}
      </button>
      {!valid && <span className="hint warn-text">A whole number, 0 or more.</span>}
      {wait && changed && <span className="hint">{wait}</span>}
      {recorded}
    </div>
  );
}
