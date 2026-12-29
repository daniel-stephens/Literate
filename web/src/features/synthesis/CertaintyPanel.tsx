// Certainty of evidence per outcome, adapted from GRADE (H8-6b): the agent rates each domain with a
// reason, the default level is computed on the server, and a person may override it with a reason.
import { useState } from "react";
import { api, type CertaintyDomain, type CertaintyLevel, type CertaintyRow, type SynthesisPlanView } from "../../api";
import { useLoad } from "../../data/useLoad";
import { outcomesOf } from "./SynthesisPlanPanel";
import { useJob } from "../../useJob";
import { cannot, useCanAct, useRunWait } from "../../access";

export const LEVELS: Record<CertaintyLevel, string> = { high: "High", moderate: "Moderate", low: "Low", very_low: "Very low" };
/** The domains as the API's ``core/certainty.py`` names them (Dybå & Dingsøyr 2008). */
const DOMAINS: Record<CertaintyDomain, string> = {
  risk_of_bias: "Study quality (risk of bias)",
  consistency: "Consistency",
  directness: "Directness",
  imprecision: "Imprecise or sparse data",
  reporting_bias: "Reporting bias",
};
const RATINGS = { no_serious: "No serious concern", serious: "Serious", very_serious: "Very serious", not_assessed: "Not assessed" };

interface Props {
  slug: string;
  person: string;
  view: SynthesisPlanView;
  closed: boolean;
  onChanged: () => void;
}

export default function CertaintyPanel({ slug, person, view, closed, onChanged }: Props) {
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const certainty = view.certainty;
  const outcomes = outcomesOf(view, view.approved?.plan);
  const name = (id: string) => outcomes.find((o) => o.id === id)?.name ?? id;
  // a study is named by its paper's title, not its id; the id stands in until the library is read
  const library = useLoad(`certainty-papers:${slug}`, () => api.papers(slug));
  const title = (id: string) => library.data?.papers.find((p) => p.id === id)?.title ?? id;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  async function rate() {
    setError(null);
    try {
      setJobId((await api.rateCertainty(slug)).job_id);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const running = jobId !== null;
  return (
    <section className="screen-controls certainty" aria-label="Certainty (adapted from GRADE)">
      <h3>Certainty (adapted from GRADE)</h3>
      <p className="hint">
        GRADE as Dybå &amp; Dingsøyr (2008) applied it to software engineering. The default is computed from the starting
        level: one level down for each serious domain, two for each very serious one, never below very low.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {view.approved === null && <p className="quiet">Approve a synthesis plan first; certainty is rated under it.</p>}
      {view.approved !== null && certainty === null && !running && <p className="quiet">Not rated yet.</p>}
      {certainty !== null && view.approved !== null && certainty.plan_version !== view.approved.version && (
        <p className="hint warn">
          Rated under plan v{certainty.plan_version}; plan v{view.approved.version} is approved now. Rate again.
        </p>
      )}
      {certainty?.rows.map((row) => (
        <CertaintyOutcome
          key={`${row.outcome_id}-v${certainty.version}`}
          slug={slug}
          person={person}
          row={row}
          name={name(row.outcome_id)}
          studies={row.study_ids.map(title)}
          closed={closed}
          onChanged={onChanged}
        />
      ))}
      {!closed && view.approved !== null && (
        <div className="actions">
          <button type="button" disabled={!named || running || runWait !== null}
            title={runWait ?? undefined}
            onClick={() => void rate()}
          >
            {running ? "Rating certainty…" : certainty === null ? "Rate certainty with the agent" : "Rate again with the agent"}
          </button>
        </div>
      )}
    </section>
  );
}

interface RowProps {
  slug: string;
  person: string;
  row: CertaintyRow;
  name: string;
  /** The studies the rating rests on, by their papers' titles. */
  studies: string[];
  closed: boolean;
  onChanged: () => void;
}

function CertaintyOutcome({ slug, person, row, name, studies, closed, onChanged }: RowProps) {
  const [level, setLevel] = useState<CertaintyLevel>(row.override?.level ?? row.default);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const may = useCanAct(person);
  const ready = may && reason.trim() !== "" && !busy;

  async function override(to: CertaintyLevel | null) {
    setError(null);
    setBusy(true);
    try {
      await api.overrideCertainty(slug, person.trim(), row.outcome_id, to, reason.trim());
      setReason("");
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const shown = row.override?.level ?? row.default;
  return (
    <section className="certainty-row" aria-label={`Certainty of ${name}`}>
      <h4>
        {row.outcome_id}: {name} <span className="pill">{LEVELS[shown]}</span>
      </h4>
      <p>{row.finding}</p>
      <p className="hint">Studies: {studies.join("; ")}</p>
      <div className="wide-table">
        <table className="data">
          <caption className="visually-hidden">Domains for {name}</caption>
          <thead>
            <tr>
              <th scope="col">Domain</th>
              <th scope="col">Rating</th>
              <th scope="col">Reason</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">Starting level</th>
              <td>{LEVELS[row.start]}</td>
              <td>{row.start_reason}</td>
            </tr>
            {(Object.keys(DOMAINS) as CertaintyDomain[]).map((key) => {
              const domain = row.domains[key];
              return (
                <tr key={key}>
                  <th scope="row">{DOMAINS[key]}</th>
                  <td>{domain ? RATINGS[domain.rating] : "Missing"}</td>
                  <td>
                    {domain?.reason}
                    {domain && domain.appraisal_ids.length > 0 && (
                      <span className="hint"> Appraisal records: {domain.appraisal_ids.join(", ")}</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p>
        Computed default: <strong>{LEVELS[row.default]}</strong>
      </p>
      {row.override && (
        <p data-testid="override">
          Overridden to {LEVELS[row.override.level]} by {row.override.by}: {row.override.reason}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!closed && (
        <div className="override-form">
          <label className="field">
            Certainty for {name}
            <select value={level} onChange={(e) => setLevel(e.target.value as CertaintyLevel)}>
              {Object.entries(LEVELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            Reason for {name}
            <textarea value={reason} onChange={(e) => setReason(e.target.value)} />
          </label>
          <div className="actions">
            <button type="button" disabled={!ready} onClick={() => void override(level)}>
              Override
            </button>
            {row.override && (
              <button type="button" className="secondary" disabled={!ready} onClick={() => void override(null)}>
                Clear the override
              </button>
            )}
          </div>
          {!ready && !busy && <p className="hint">{may ? "An override needs a reason." : cannot("override a rating")}</p>}
        </div>
      )}
    </section>
  );
}
