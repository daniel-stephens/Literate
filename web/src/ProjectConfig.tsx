// Project configuration: which agent drafts and chats, which databases gather uses, and whether
// those databases answer. The choices are saved on the server for this review (config.yaml), so
// the CLI and the gather stages use them too; budget, keys and approvals come from the server's
// environment, so the page shows them and says which variable changes each.
import { useEffect, useState } from "react";
import { api, type ApiError, type ConnectorCheck, type ReviewConfig, type ServerConfig } from "./api";
import { DEFAULTS, RUNTIME_LABEL, announceConfig, connectorLabel, useReviewConfig } from "./reviewConfig";

const OLD_SERVER =
  "This server does not report its configuration. Update Literate and restart `literate serve` to configure the agent here.";

interface Props {
  slug: string;
  spent: number;
  /** The person's name; saving a change records who made it. */
  person: string;
}

export default function ProjectConfig({ slug, spent, person }: Props) {
  const [server, setServer] = useState<ServerConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { config: saved, error: configError } = useReviewConfig(slug);
  const [saving, setSaving] = useState(false);
  const [model, setModel] = useState("");
  const [status, setStatus] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, ConnectorCheck> | null>(null);
  const [checking, setChecking] = useState(false);
  const named = person.trim() !== "";

  useEffect(() => {
    let current = true;
    api
      .config()
      .then((loaded) => {
        if (!current) return;
        if (Array.isArray(loaded?.runtimes) && Array.isArray(loaded.connectors)) setServer(loaded);
        else setError(OLD_SERVER);
      })
      .catch((err: ApiError) => {
        if (current) setError(err.status === 404 ? OLD_SERVER : err.message);
      });
    return () => {
      current = false;
    };
  }, []);

  // the field follows the saved model when it changes (a save, another view); typing stays local
  const [modelFor, setModelFor] = useState<string | null | undefined>(undefined);
  if (saved !== null && saved.model !== modelFor) {
    setModelFor(saved.model);
    setModel(saved.model ?? "");
  }

  useEffect(() => {
    if (status === null) return;
    const timer = setTimeout(() => setStatus(null), 2500);
    return () => clearTimeout(timer);
  }, [status]);

  // one save at a time: the next one builds on what the server has, not on a value in flight
  async function save(change: Partial<ReviewConfig>) {
    if (!named || saving) return;
    const next = { ...(saved ?? DEFAULTS), ...change };
    setSaving(true);
    try {
      const stored = await api.saveReviewConfig(slug, person.trim(), next);
      setError(null);
      setStatus("Saved");
      announceConfig(slug, stored);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function check() {
    setChecking(true);
    try {
      const result = await api.checkConnectors();
      setChecks(Object.fromEntries(result.connectors.map((c) => [c.name, c])));
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setChecking(false);
    }
  }

  if (configError) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="error" role="alert">
          This review's configuration cannot be read: {configError}
        </p>
      </section>
    );
  }
  if (error && server === null) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">{error}</p>
      </section>
    );
  }
  if (server === null || saved === null) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">Loading what this server can run…</p>
      </section>
    );
  }

  const choice = saved.runtime ?? "";
  const runtimes = server.runtimes.filter((r) => r.name !== "fake" || choice === "fake");
  const fallback = server.runtimes.find((r) => r.name === server.default_runtime);
  const chosen = server.runtimes.find((r) => r.name === choice) ?? fallback;
  const modelPlaceholder = chosen?.default_model ?? "the runtime's default";
  const priced = chosen?.models ?? [];
  const budget = server.budget_usd;
  const share = budget && budget > 0 ? Math.min(1, spent / budget) : 0;
  const ready = new Set(server.connectors.filter((c) => c.ready).map((c) => c.name));
  const inUse = (name: string) => (saved.databases === null ? ready.has(name) : saved.databases.includes(name));
  const using = server.connectors.filter((c) => inUse(c.name)).length;

  function toggle(name: string, on: boolean) {
    const current = server!.connectors.map((c) => c.name).filter(inUse);
    const next = on ? [...current, name] : current.filter((n) => n !== name);
    void save({ databases: next });
  }

  return (
    <section className="config" aria-labelledby="config-title">
      <div className="config-head">
        <h2 id="config-title">Configuration</h2>
        {status && (
          <span className="pill approved" role="status">
            {status}
          </span>
        )}
      </div>

      {!named && <p className="error">Enter your name above to change this review's configuration.</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {server.problems.length > 0 && (
        <div className="error" role="alert">
          <strong>The server's settings need a fix:</strong>
          <ul>
            {server.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      <fieldset className="config-group" disabled={!named || saving}>
        <legend>Agent</legend>
        <p className="hint">
          The model every agent in this review uses: scoping, chat, queries, snowball, filter, review and
          synthesis. Saved for this review, so <code>literate run</code> uses it too; <code>--runtime</code>{" "}
          and <code>--model</code> override it for one run.
        </p>
        <div className="runtime-options" role="radiogroup" aria-label="Runtime">
          <RuntimeOption
            id=""
            title={`Server default${fallback ? `: ${RUNTIME_LABEL[fallback.name] ?? fallback.name}` : ""}`}
            detail={
              fallback
                ? `${fallback.default_model ?? ""} · set with ${server.runtime_env}`
                : `${server.runtime_env} is not valid`
            }
            ready={fallback?.ready ?? false}
            reason={fallback?.reason ?? null}
            checked={choice === ""}
            onPick={() => void save({ runtime: null, model: null })}
          />
          {runtimes.map((runtime) => (
            <RuntimeOption
              key={runtime.name}
              id={runtime.name}
              title={RUNTIME_LABEL[runtime.name] ?? runtime.name}
              detail={runtime.default_model ?? ""}
              ready={runtime.ready}
              reason={runtime.reason}
              checked={choice === runtime.name}
              onPick={() => void save({ runtime: runtime.name, model: null })}
            />
          ))}
        </div>
        <label className="model-field">
          Model
          <span className="model-row">
            <input
              aria-label="Model"
              list="priced-models"
              value={model}
              placeholder={modelPlaceholder}
              onChange={(e) => setModel(e.target.value)}
              onBlur={() => model.trim() !== (saved.model ?? "") && void save({ model: model.trim() || null })}
              onKeyDown={(e) => {
                if (e.key === "Enter") void save({ model: model.trim() || null });
              }}
            />
            <datalist id="priced-models">
              {priced.map((m) => (
                <option key={m.id} value={m.id}>
                  {`$${m.input_usd} in / $${m.output_usd} out per 1M tokens`}
                </option>
              ))}
            </datalist>
            {(saved.runtime || saved.model) && (
              <button type="button" className="secondary" onClick={() => void save({ runtime: null, model: null })}>
                Use server default
              </button>
            )}
          </span>
          <span className="hint">
            Leave empty for {modelPlaceholder}
            {chosen?.model_env ? ` (the server's ${chosen.model_env})` : ""}.
            {model.trim() !== "" && priced.length > 0 && !isPriced(model.trim(), priced)
              ? ` This model has no price in the cost tracker, so it is charged at the most expensive rate${
                  server.fallback_price
                    ? ` ($${server.fallback_price.input_usd} in / $${server.fallback_price.output_usd} out per 1M tokens)`
                    : ""
                } and uses the budget up faster.`
              : ""}
          </span>
        </label>
      </fieldset>

      <fieldset className="config-group" disabled={!named || saving}>
        <legend>
          Databases{" "}
          <span className="count">
            {using} of {server.connectors.length} in use
          </span>
        </legend>
        <ul className="connector-status">
          {server.connectors.map((connector) => {
            const result = checks?.[connector.name];
            return (
              <li key={connector.name} className={connector.ready ? "ready" : "missing"}>
                <label className="connector-pick">
                  <input
                    type="checkbox"
                    aria-label={`Use ${connectorLabel(connector.name)}`}
                    checked={inUse(connector.name)}
                    disabled={!connector.ready && !inUse(connector.name)}
                    onChange={(e) => toggle(connector.name, e.target.checked)}
                  />
                  <span>
                    <strong>{connectorLabel(connector.name)}</strong>
                    <span className="hint">
                      {connector.ready ? "Ready" : `Can't run here: ${connector.reason}`}
                    </span>
                    {result && <CheckResult result={result} />}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
        <div className="actions">
          <button type="button" className="secondary" disabled={checking} onClick={() => void check()}>
            {checking ? "Testing connections…" : "Test connections"}
          </button>
          {saved.databases !== null && (
            <button type="button" className="secondary" onClick={() => void save({ databases: null })}>
              Use every ready database
            </button>
          )}
        </div>
        <p className="hint">
          Searches and citation lookups use only the databases ticked here. A database turned off, or one
          that can't run, is recorded with its reason. Add keys to the server's <code>.env</code>, then
          restart <code>literate serve</code>.
        </p>
      </fieldset>

      <fieldset className="config-group">
        <legend>Budget</legend>
        {budget === null ? (
          <p className="quiet">The budget is not set correctly on the server.</p>
        ) : (
          <>
            <p className="budget-line">
              <strong>${spent.toFixed(2)}</strong> of ${budget.toFixed(2)} spent on this review
            </p>
            <span
              className={`meter${share >= 0.8 ? " high" : ""}`}
              role="meter"
              aria-label="Budget used"
              aria-valuemin={0}
              aria-valuemax={budget}
              aria-valuenow={spent}
            >
              <span style={{ width: `${Math.max(share * 100, spent > 0 ? 2 : 0)}%` }} />
            </span>
          </>
        )}
        <p className="hint">
          A call that would pass the budget is refused. Change it with <code>{server.budget_env}</code> on
          the server, then restart <code>literate serve</code>.
        </p>
      </fieldset>

      <fieldset className="config-group">
        <legend>Approvals</legend>
        {server.auto_approve ? (
          <p className="error">
            Auto-approve is on (<code>LITERATE_AUTO_APPROVE=1</code>). Stages can advance without a person. It
            is meant for the evaluation run only.
          </p>
        ) : (
          <p className="quiet">Only a person can approve a stage. Every approval records who made it.</p>
        )}
      </fieldset>
    </section>
  );
}

/** Whether the cost tracker prices ``model``: an exact id, or one with a snapshot date added. */
function isPriced(model: string, priced: { id: string }[]): boolean {
  const base = model.replace(/-\d{4}-\d{2}-\d{2}$/, "").replace(/-\d{8}$/, "");
  return priced.some((m) => m.id === model || m.id === base);
}

function CheckResult({ result }: { result: ConnectorCheck }) {
  if (result.status === "ok") {
    const hits = result.total === null ? "" : ` · ${result.total.toLocaleString()} records`;
    return <span className="rt-status ok">{`Connected (${result.ms} ms${hits})`}</span>;
  }
  if (result.status === "skipped") return <span className="rt-status off">{`Not tested: ${result.reason}`}</span>;
  return <span className="rt-status off">{`Failed: ${result.reason}`}</span>;
}

function RuntimeOption({
  id,
  title,
  detail,
  ready,
  reason,
  checked,
  onPick,
}: {
  id: string;
  title: string;
  detail: string;
  ready: boolean;
  reason: string | null;
  checked: boolean;
  onPick: () => void;
}) {
  return (
    <label className={`runtime${checked ? " chosen" : ""}${ready ? "" : " unavailable"}`}>
      <input
        type="radio"
        name="runtime"
        value={id}
        checked={checked}
        disabled={!ready && !checked}
        onChange={onPick}
      />
      <span>
        <strong>{title}</strong>
        {detail && <span className="hint">{detail}</span>}
        <span className={ready ? "rt-status ok" : "rt-status off"}>{ready ? "Ready" : `Not available: ${reason}`}</span>
      </span>
    </label>
  );
}
