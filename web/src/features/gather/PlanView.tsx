// A query plan (H2-14, H13-1c): its concepts and keywords, a query for each database and what they
// leave out, read or edited. The open edits are held by the caller. Used by Gather's search step and
// by query help (SearchQueries.tsx).
import type { ReactNode } from "react";
import type { PlanEdit, QueryPlan } from "../../api";
import { CONNECTOR_LABEL, connectorLabel } from "../../reviewConfig";

/** The names of a plan's queries: "arXiv query", and "arXiv query 2" for a database's second. */
function queryNames(queries: { database: string }[], label: (database: string) => string): string[] {
  const seen: Record<string, number> = {};
  return queries.map((q) => {
    seen[q.database] = (seen[q.database] ?? 0) + 1;
    return `${label(q.database)} query${seen[q.database] > 1 ? ` ${seen[q.database]}` : ""}`;
  });
}

type ConceptDraft = { name: string; terms: string };

/** Keywords as typed, one per line, without blanks or repeats. */
function termsOf(text: string): string[] {
  return [...new Set(text.split("\n").map((t) => t.trim()).filter(Boolean))];
}

/** The edits open on a query plan. Queries are keyed by their position: a database may have several (H13-1b). */
export interface PlanDraft {
  drafts: Record<number, string>;
  removed: number[];
  added: { database: string; query: string }[];
  concepts: ConceptDraft[] | null;
}
export const NO_EDITS: PlanDraft = { drafts: {}, removed: [], added: [], concepts: null };

/** Whether any edit of the plan is open (typed, added or removed, saved or not). */
export function editsOpen(d: PlanDraft): boolean {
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
export function PlanView({
  plan,
  edit,
  label = connectorLabel,
  about,
}: {
  plan: QueryPlan;
  edit?: PlanEditing;
  /** What a database is called. */
  label?: (database: string) => string;
  /** What to show under a query; `name` tells it from the others ("Scopus query 2"). */
  about?: (query: QueryPlan["queries"][number], name: string) => ReactNode;
}) {
  const value = edit?.draft ?? NO_EDITS;
  const { drafts, removed, added, concepts } = value;
  const change = (part: Partial<PlanDraft>) => edit?.setDraft({ ...value, ...part });
  const setDrafts = (next: PlanDraft["drafts"]) => change({ drafts: next });
  const setRemoved = (next: number[]) => change({ removed: next });
  const setAdded = (next: PlanDraft["added"]) => change({ added: next });
  const setConcepts = (next: ConceptDraft[] | null) => change({ concepts: next });
  const names = queryNames(plan.queries, label);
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
                <strong>{label(q.database)}</strong>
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
              {about?.(q, names[i])}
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
