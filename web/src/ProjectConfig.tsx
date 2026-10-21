// Project configuration: which agent drafts and chats, which databases gather uses, and whether
// those databases answer. The choices are saved on the server for this review (config.yaml), so
// the CLI and the gather stages use them too; budget, keys and approvals come from the server's
// environment, so the page shows them and says which variable changes each.
import { useEffect, useState } from "react";
import { api, type ApiError, type ConnectorCheck, type ReviewConfig, type ServerConfig } from "./api";
import { DEFAULTS, announceConfig, connectorLabel, useReviewConfig } from "./reviewConfig";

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
  const [status, setStatus] = useState<string | null>(null);
  const [checks, setChecks] = useState<Record<string, ConnectorCheck>>({});
  const [testing, setTesting] = useState<Set<string>>(new Set());
  const [testedAt, setTestedAt] = useState<Date | null>(null);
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

  /** Test ``names`` (default: every database); each answer replaces that database's last one. */
  async function check(names?: string[]) {
    const which = names ?? server?.connectors.map((c) => c.name) ?? [];
    setTesting((now) => new Set([...now, ...which]));
    try {
      const result = await api.checkConnectors(names);
      setChecks((now) => ({ ...now, ...Object.fromEntries(result.connectors.map((c) => [c.name, c])) }));
      setTestedAt(new Date());
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setTesting((now) => new Set([...now].filter((name) => !which.includes(name))));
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

      <fieldset className="config-group">
        <legend>
          Databases{" "}
          <span className="count">
            {using} of {server.connectors.length} in use
          </span>
        </legend>
        <DatabaseStatus
          checks={checks}
          inUse={server.connectors.map((c) => c.name).filter(inUse)}
          testing={testing.size > 0}
          testedAt={testedAt}
          onTestAll={() => void check()}
        />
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
                    disabled={!named || saving || (!connector.ready && !inUse(connector.name))}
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
                <button
                  type="button"
                  className="secondary small connector-test"
                  aria-label={`Test ${connectorLabel(connector.name)}`}
                  disabled={testing.has(connector.name)}
                  onClick={() => void check([connector.name])}
                >
                  {testing.has(connector.name) ? "Testing…" : "Test"}
                </button>
              </li>
            );
          })}
        </ul>
        {saved.databases !== null && (
          <div className="actions">
            <button
              type="button"
              className="secondary"
              disabled={!named || saving}
              onClick={() => void save({ databases: null })}
            >
              Use every ready database
            </button>
          </div>
        )}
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

/** How the databases in use answered their last test, with Test all. */
function DatabaseStatus({
  checks,
  inUse,
  testing,
  testedAt,
  onTestAll,
}: {
  checks: Record<string, ConnectorCheck>;
  inUse: string[];
  testing: boolean;
  testedAt: Date | null;
  onTestAll: () => void;
}) {
  const tested = inUse.filter((name) => checks[name]);
  const untested = inUse.length - tested.length;
  const connected = tested.filter((name) => checks[name].status === "ok").length;
  const tone =
    tested.length === 0 ? "checking" : connected < tested.length ? (connected === 0 ? "off" : "warn") : untested ? "checking" : "on";
  return (
    <div className={`db-status llm-bar ${tone}`} role="status">
      <span className="dot" aria-hidden="true" />
      <div className="llm-bar-text">
        <strong>
          {tested.length === 0
            ? "Connections not tested yet"
            : untested > 0
              ? `${connected} of ${tested.length} tested connected · ${untested} not tested yet`
              : `${connected} of ${inUse.length} databases in use connected`}
        </strong>
        <span className="hint">
          {testedAt ? `Last tested at ${testedAt.toLocaleTimeString()}` : "Each test is a one-record live search."}
        </span>
      </div>
      <button type="button" className="small" disabled={testing} onClick={onTestAll}>
        {testing ? "Testing…" : "Test all"}
      </button>
    </div>
  );
}

function CheckResult({ result }: { result: ConnectorCheck }) {
  if (result.status === "ok") {
    const hits = result.total === null ? "" : ` · ${result.total.toLocaleString()} records`;
    return <span className="rt-status ok">{`Connected (${result.ms} ms${hits})`}</span>;
  }
  if (result.status === "skipped") return <span className="rt-status off">{`Not tested: ${result.reason}`}</span>;
  return <span className="rt-status off">{`Failed: ${result.reason}`}</span>;
}
