// The review's databases, shown like its LLM connection: one status bar on the Project page (how
// many are in use, how many answered their last test, Test all, Manage…) and a modal with the
// list, where databases are turned on or off and tested one at a time. The choice is saved on the
// server for this review (config.yaml); searches and citation lookups use only these databases.
import { useEffect, useRef, useState } from "react";
import { api, type ConnectorCheck, type ReviewConfig, type ServerConfig } from "./api";
import { DEFAULTS, announceConfig, connectorLabel, useReviewConfig } from "./reviewConfig";
import { useCanAct } from "./access";

export default function DatabaseConnection({ slug, person }: { slug: string; person: string }) {
  const [server, setServer] = useState<ServerConfig | null>(null);
  const { config: saved, error: configError } = useReviewConfig(slug);
  const [checks, setChecks] = useState<Record<string, ConnectorCheck>>({});
  const [testing, setTesting] = useState<Set<string>>(new Set());
  const [testedAt, setTestedAt] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [managing, setManaging] = useState(false);
  const [saving, setSaving] = useState(false);
  const named = useCanAct(person);

  useEffect(() => {
    let current = true;
    api
      .config()
      .then((loaded) => {
        if (current && Array.isArray(loaded?.connectors)) setServer(loaded);
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, []);

  /** Test ``names`` (default: every database); each answer replaces that database's last one. */
  async function check(names?: string[]) {
    if (testing.size > 0) return; // one check at a time: answers never arrive out of order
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

  // one save at a time: the next one builds on what the server has, not on a value in flight
  async function save(databases: string[] | null) {
    if (!named || saving || saved === null) return;
    setSaving(true);
    try {
      const next: ReviewConfig = { ...DEFAULTS, ...saved, databases };
      announceConfig(slug, await api.saveReviewConfig(slug, person.trim(), next));
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (configError) {
    return (
      <p className="error" role="alert">
        This review's databases cannot be read: {configError}
      </p>
    );
  }
  if (server === null || saved === null) {
    return (
      <section className="llm-bar checking" aria-label="Databases">
        <span className="dot" aria-hidden="true" />
        <div className="llm-bar-text">
          <strong>Databases</strong>
          <span className="hint">{error ?? "Loading…"}</span>
        </div>
      </section>
    );
  }

  const ready = new Set(server.connectors.filter((c) => c.ready).map((c) => c.name));
  const inUse = server.connectors
    .map((c) => c.name)
    .filter((name) => (saved.databases === null ? ready.has(name) : saved.databases.includes(name)));
  const tested = inUse.filter((name) => checks[name]);
  const untested = inUse.length - tested.length;
  const connected = tested.filter((name) => checks[name].status === "ok").length;
  const tone =
    inUse.length === 0
      ? "off"
      : tested.length === 0
        ? "checking"
        : connected < tested.length
          ? connected === 0
            ? "off"
            : "warn"
          : untested
            ? "checking"
            : "on";
  const headline =
    inUse.length === 0
      ? "Databases: none in use"
      : tested.length === 0
        ? `Databases: ${inUse.length} in use, not tested yet`
        : untested > 0
          ? `Databases: ${connected} of ${tested.length} tested connected · ${untested} not tested yet`
          : `Databases: ${connected} of ${inUse.length} in use connected`;

  return (
    <section className={`llm-bar ${tone}`} aria-label="Databases">
      <span className="dot" aria-hidden="true" />
      <div className="llm-bar-text">
        <strong>{headline}</strong>
        <span className="hint">
          {inUse.map(connectorLabel).join(", ") || "Searches and citation lookups have nothing to call."}
          {testedAt ? ` · last tested at ${testedAt.toLocaleTimeString()}` : ""}
          {error ? ` — ${error}` : ""}
        </span>
      </div>
      <button type="button" className="secondary small" disabled={testing.size > 0} onClick={() => void check()}>
        {testing.size > 0 ? "Testing…" : "Test all"}
      </button>
      <button type="button" className="small" onClick={() => setManaging(true)}>
        Manage…
      </button>
      {managing && (
        <DatabaseModal
          server={server}
          inUse={inUse}
          everyReady={saved.databases === null}
          checks={checks}
          testing={testing}
          canChange={named && !saving}
          named={named}
          onToggle={(name, on) => void save(on ? [...inUse, name] : inUse.filter((n) => n !== name))}
          onUseEveryReady={() => void save(null)}
          onTest={(names) => void check(names)}
          onClose={() => setManaging(false)}
        />
      )}
    </section>
  );
}

function DatabaseModal({
  server,
  inUse,
  everyReady,
  checks,
  testing,
  canChange,
  named,
  onToggle,
  onUseEveryReady,
  onTest,
  onClose,
}: {
  server: ServerConfig;
  inUse: string[];
  everyReady: boolean;
  checks: Record<string, ConnectorCheck>;
  testing: Set<string>;
  canChange: boolean;
  named: boolean;
  onToggle: (name: string, on: boolean) => void;
  onUseEveryReady: () => void;
  onTest: (names?: string[]) => void;
  onClose: () => void;
}) {
  const close = useRef<HTMLButtonElement>(null);
  const closing = useRef(onClose);
  useEffect(() => {
    closing.current = onClose;
  });
  // focus Done once when the modal opens; later renders (a test, a save) leave focus alone
  useEffect(() => {
    close.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") closing.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal wide"
        role="dialog"
        aria-modal="true"
        aria-labelledby="db-modal-title"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id="db-modal-title">Databases</h2>
        <p className="hint">
          Searches and citation lookups use only the databases ticked here. One turned off, or one that
          can't run, is recorded with its reason. Keys go in the server's <code>.env</code>; restart the
          server after adding one.
        </p>
        {!named && <p className="error">Enter your name above to change which databases are used.</p>}
        <ul className="connector-status">
          {server.connectors.map((connector) => {
            const result = checks[connector.name];
            const on = inUse.includes(connector.name);
            return (
              <li key={connector.name} className={connector.ready ? "ready" : "missing"}>
                <label className="connector-pick">
                  <input
                    type="checkbox"
                    aria-label={`Use ${connectorLabel(connector.name)}`}
                    checked={on}
                    disabled={!canChange || (!connector.ready && !on)}
                    onChange={(e) => onToggle(connector.name, e.target.checked)}
                  />
                  <span>
                    <strong>{connectorLabel(connector.name)}</strong>
                    {connector.ready ? (
                      <span className="hint">Ready</span>
                    ) : (
                      <span className="hint reason" title={`Can't run here: ${connector.reason}`}>
                        {`Can't run here: ${connector.reason}`}
                      </span>
                    )}
                    {result && <CheckResult result={result} />}
                  </span>
                </label>
                <button
                  type="button"
                  className="secondary small connector-test"
                  aria-label={`Test ${connectorLabel(connector.name)}`}
                  disabled={testing.size > 0}
                  onClick={() => onTest([connector.name])}
                >
                  {testing.has(connector.name) ? "Testing…" : "Test"}
                </button>
              </li>
            );
          })}
        </ul>
        <div className="modal-actions">
          <button type="button" className="secondary" disabled={testing.size > 0} onClick={() => onTest()}>
            {testing.size > 0 ? "Testing…" : "Test all"}
          </button>
          {!everyReady && (
            <button type="button" className="secondary" disabled={!canChange} onClick={onUseEveryReady}>
              Use every ready database
            </button>
          )}
          <span className="spacer" />
          <button ref={close} type="button" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>
  );
}

function CheckResult({ result }: { result: ConnectorCheck }) {
  if (result.status === "ok") {
    const hits = result.total === null ? "" : ` · ${result.total.toLocaleString()} records`;
    return <span className="rt-status ok">{`Connected (${result.ms} ms${hits})`}</span>;
  }
  const text = result.status === "skipped" ? `Not tested: ${result.reason}` : `Failed: ${result.reason}`;
  // a long reason is clamped to three lines (index.css); the whole of it is on hover
  return (
    <span className="rt-status off reason" title={text}>
      {text}
    </span>
  );
}
