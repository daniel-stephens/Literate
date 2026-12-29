// "Check a model" on the Filter page (H13-6c): before a review runs on a model, a person checks it
// against papers they have already decided at title/abstract. The model screens a sample of them
// (10 to 50, half included and half excluded where there are enough) and the server compares its
// decisions with the person's (core/model_check.py). The check is a job; its result lists the
// agreement, Cohen's kappa and each disagreement with the model's reason. Nothing is decided by it.
// The model is the review's own, one of the server's providers, or (for an owner) one of their
// own model connections. A refusal (too few decided papers, not your connection) is the server's.
import { useCallback, useEffect, useState } from "react";
import { api, type ModelCheck as Check, type ModelCheckRequest, type ModelConnection, type ServerConfig } from "../../api";
import { loadServerConfig } from "../../data/serverConfig";
import { useCanAct } from "../../access";
import { CostEstimate, usd } from "../../CostEstimate";
import { RUNTIME_LABEL } from "../../reviewConfig";
import { useJob } from "../../useJob";

const MIN_SIZE = 10; // core/model_check.py MIN_DECIDED
const MAX_SIZE = 50; // core/model_check.py MAX_SIZE
const DEFAULT_SIZE = 20; // core/model_check.py DEFAULT_SIZE

const pct = (value: number | null) => (value === null ? "not known" : `${Math.round(value * 100)}%`);

/** Who or what a check checked: its connection by name, else its runtime and model. */
export function checkedModel(check: Check): string {
  const model = check.model ?? "its default model";
  if (check.connection !== null) return `${check.connection_name ?? `connection ${check.connection}`} (${model})`;
  return `${RUNTIME_LABEL[check.runtime] ?? check.runtime} · ${model}`;
}

/** The request for a choice in the model list: "" (the review's), "runtime:<name>" or "connection:<id>". */
function request(choice: string, size: number, server: ServerConfig | null): ModelCheckRequest {
  const [kind, value] = choice.split(":");
  if (kind === "connection") return { connection: Number(value), size };
  if (kind === "runtime") {
    const model = server?.runtimes.find((r) => r.name === value)?.default_model ?? undefined;
    return { runtime: value, ...(model ? { model } : {}), size };
  }
  return { size };
}

interface Props {
  slug: string;
  person: string;
  /** Whether the caller owns the review: only an owner may check one of their own connections. */
  owner: boolean;
}

export default function ModelCheck({ slug, person, owner }: Props) {
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [server, setServer] = useState<ServerConfig | null>(null);
  const [connections, setConnections] = useState<ModelConnection[]>([]);
  const [connectionsError, setConnectionsError] = useState<string | null>(null);
  const [choice, setChoice] = useState("");
  const [size, setSize] = useState(String(DEFAULT_SIZE));
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);

  const load = useCallback(() => {
    api.modelChecks(slug).then(
      (found) => {
        setChecks(Array.isArray(found?.checks) ? found.checks : []);
        setLoadError(null);
      },
      (err: Error) => setLoadError(err.message),
    );
  }, [slug]);
  useEffect(load, [load]);
  useEffect(() => {
    loadServerConfig().then(
      (found) => setServer(Array.isArray(found?.runtimes) ? found : null),
      () => setServer(null), // the review's own model is still offered
    );
  }, []);
  useEffect(() => {
    if (!owner) return;
    api.connections().then(
      (found) => setConnections(Array.isArray(found) ? found : []),
      (err: Error) => setConnectionsError(err.message), // kept apart: starting a check does not clear it
    );
  }, [owner]);

  useJob(slug, jobId, (message) => {
    setJobId(null);
    if (message) setError(message);
    load();
  });

  const wanted = Number(size);
  const valid = Number.isInteger(wanted) && wanted >= MIN_SIZE && wanted <= MAX_SIZE;
  const runtimes = (server?.runtimes ?? []).filter((r) => r.ready && r.name !== "fake");

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const { job_id } = await api.checkModel(slug, person.trim(), request(choice, wanted, server));
      setJobId(job_id);
    } catch (err) {
      setError((err as Error).message); // the server's words: too few decided papers, not yours
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="blind-check model-check" aria-label="Check a model">
      <h2>Check a model</h2>
      <p className="quiet">
        A model screens a sample of the papers you have already included or excluded, and its decisions are compared with
        yours. Use it to see how far a model agrees with you before the review runs on it. It decides nothing.
      </p>
      <div className="model-check-form">
        <label>
          Model{" "}
          <select value={choice} onChange={(e) => setChoice(e.target.value)} disabled={jobId !== null}>
            <option value="">This review's model</option>
            {runtimes.map((r) => (
              <option key={r.name} value={`runtime:${r.name}`}>
                {RUNTIME_LABEL[r.name] ?? r.name}
                {r.default_model ? ` · ${r.default_model}` : ""} (this server's)
              </option>
            ))}
            {connections.map((c) => (
              <option key={c.id} value={`connection:${c.id}`}>
                {c.name} · {c.model} (your connection)
              </option>
            ))}
          </select>
        </label>{" "}
        <label>
          Papers{" "}
          <input
            type="number"
            min={MIN_SIZE}
            max={MAX_SIZE}
            value={size}
            disabled={jobId !== null}
            onChange={(e) => setSize(e.target.value)}
          />
        </label>{" "}
        <button type="button" disabled={!named || busy || !valid || jobId !== null} onClick={() => void start()}>
          {jobId !== null ? "Checking…" : "Check the model"}
        </button>
        {!valid && <span className="hint warn-text"> A check takes {MIN_SIZE} to {MAX_SIZE} papers.</span>}
      </div>
      {valid && (
        <CostEstimate
          slug={slug}
          run="screening.model_check"
          size={wanted}
          running={jobId !== null}
          label="Cost estimate of the model check"
          warnings={false}
        />
      )}
      {choice !== "" && valid && (
        <p className="hint">The estimate is on the review's model; the other models are listed under it.</p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {connectionsError && <p className="error">Your model connections cannot be read: {connectionsError}</p>}
      {loadError && <p className="error">The earlier checks cannot be read: {loadError}</p>}
      {checks !== null && checks.length > 0 && (
        <div className="model-check-results">
          <h3>Latest checks</h3>
          {checks.map((check, n) => (
            <CheckResult key={`${check.time ?? ""}-${n}`} check={check} />
          ))}
        </div>
      )}
    </section>
  );
}

function CheckResult({ check }: { check: Check }) {
  const when = check.time ? new Date(check.time).toLocaleString() : null;
  return (
    <article className="model-check-result" aria-label={`Check of ${checkedModel(check)}`}>
      <p>
        <strong>{checkedModel(check)}</strong>
        {when ? `, ${when}` : ""} by {check.by}
        {check.connection_host ? ` · papers sent to ${check.connection_host}` : ""} · {usd(check.cost_usd)}
      </p>
      {check.stopped && (
        <p className="warning">
          <strong>Stopped early ({check.stopped === "budget" ? "the budget ran out" : check.stopped}):</strong> only{" "}
          {check.n} of {check.size} papers were judged.
        </p>
      )}
      <dl className="model-check-terms">
        <dt>Agreement</dt>
        <dd>
          {pct(check.agreement)} of {check.n} papers
        </dd>
        <dt>Cohen's κ</dt>
        <dd>{check.kappa === null ? "not known" : check.kappa.toFixed(2)}</dd>
        <dt>Not judged</dt>
        <dd>{check.not_judged.length}</dd>
      </dl>
      {check.disagreements.length === 0 ? (
        <p className="quiet">No disagreements.</p>
      ) : (
        <div className="wide-table">
          <table className="model-check-disagreements">
            <caption>
              {check.disagreements.length} disagreement{check.disagreements.length === 1 ? "" : "s"}
            </caption>
            <thead>
              <tr>
                <th scope="col">Paper</th>
                <th scope="col">Person</th>
                <th scope="col">Model</th>
                <th scope="col">The model's reason</th>
              </tr>
            </thead>
            <tbody>
              {check.disagreements.map((d) => (
                <tr key={d.paper_id}>
                  <td>{d.title || d.paper_id}</td>
                  <td>{d.person}</td>
                  <td>{d.model}</td>
                  <td>{d.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </article>
  );
}
