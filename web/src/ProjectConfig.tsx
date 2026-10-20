// Project configuration: which agent drafts and chats, and what the server can run with.
// The agent choice is saved in this browser; budget, keys and approvals come from the server's
// environment, so the page shows them and says which variable changes each.
import { useEffect, useState } from "react";
import { RUNTIME_LABEL, SERVER_DEFAULT, saveChoice, useAgentChoice } from "./agentChoice";
import { api, type ApiError, type ServerConfig } from "./api";

const OLD_SERVER =
  "This server does not report its configuration. Update Literate and restart `literate serve` to configure the agent here.";

const CONNECTOR_LABEL: Record<string, string> = {
  arxiv: "arXiv",
  pubmed: "PubMed",
  openalex: "OpenAlex",
  semantic_scholar: "Semantic Scholar",
  crossref: "Crossref",
  ieee: "IEEE Xplore",
  acm: "ACM",
  scopus: "Scopus",
};

export default function ProjectConfig({ slug, spent }: { slug: string; spent: number }) {
  const [config, setConfig] = useState<ServerConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const choice = useAgentChoice(slug);
  const [model, setModel] = useState(choice.model);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let current = true;
    api
      .config()
      .then((loaded) => {
        if (!current) return;
        if (Array.isArray(loaded?.runtimes) && Array.isArray(loaded.connectors)) setConfig(loaded);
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
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), 2000);
    return () => clearTimeout(timer);
  }, [saved]);

  function save(runtime: string, nextModel: string) {
    saveChoice(slug, { runtime, model: nextModel.trim() });
    setSaved(true);
  }

  if (error) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">{error}</p>
      </section>
    );
  }
  if (config === null) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">Loading what this server can run…</p>
      </section>
    );
  }

  const runtimes = config.runtimes.filter((r) => r.name !== "fake" || choice.runtime === "fake");
  const fallback = config.runtimes.find((r) => r.name === config.default_runtime);
  const chosen = config.runtimes.find((r) => r.name === choice.runtime) ?? fallback;
  const modelPlaceholder = chosen?.default_model ?? "the runtime's default";
  const budget = config.budget_usd;
  const share = budget && budget > 0 ? Math.min(1, spent / budget) : 0;
  const ready = config.connectors.filter((c) => c.ready).length;

  return (
    <section className="config" aria-labelledby="config-title">
      <div className="config-head">
        <h2 id="config-title">Configuration</h2>
        {saved && (
          <span className="pill approved" role="status">
            Saved
          </span>
        )}
      </div>

      {config.problems.length > 0 && (
        <div className="error" role="alert">
          <strong>The server's settings need a fix:</strong>
          <ul>
            {config.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}

      <fieldset className="config-group">
        <legend>Agent</legend>
        <p className="hint">
          The model that drafts the protocol and answers in the chat. Saved in this browser for this
          review. In the terminal, use <code>--runtime</code> and <code>--model</code>.
        </p>
        <div className="runtime-options" role="radiogroup" aria-label="Runtime">
          <RuntimeOption
            id=""
            title={`Server default${fallback ? `: ${RUNTIME_LABEL[fallback.name] ?? fallback.name}` : ""}`}
            detail={
              fallback
                ? `${fallback.default_model ?? ""} · set with ${config.runtime_env}`
                : `${config.runtime_env} is not valid`
            }
            ready={fallback?.ready ?? false}
            reason={fallback?.reason ?? null}
            checked={choice.runtime === ""}
            onPick={() => {
              setModel("");
              save("", "");
            }}
          />
          {runtimes.map((runtime) => (
            <RuntimeOption
              key={runtime.name}
              id={runtime.name}
              title={RUNTIME_LABEL[runtime.name] ?? runtime.name}
              detail={runtime.default_model ?? ""}
              ready={runtime.ready}
              reason={runtime.reason}
              checked={choice.runtime === runtime.name}
              onPick={() => {
                setModel("");
                save(runtime.name, "");
              }}
            />
          ))}
        </div>
        <label className="model-field">
          Model
          <span className="model-row">
            <input
              aria-label="Model"
              value={model}
              placeholder={modelPlaceholder}
              onChange={(e) => setModel(e.target.value)}
              onBlur={() => model.trim() !== choice.model && save(choice.runtime, model)}
              onKeyDown={(e) => {
                if (e.key === "Enter") save(choice.runtime, model);
              }}
            />
            {(choice.runtime || choice.model) && (
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  setModel("");
                  saveChoice(slug, SERVER_DEFAULT);
                  setSaved(true);
                }}
              >
                Use server default
              </button>
            )}
          </span>
          <span className="hint">
            Leave empty for {modelPlaceholder}
            {chosen?.model_env ? ` (the server's ${chosen.model_env})` : ""}.
          </span>
        </label>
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
          A call that would pass the budget is refused. Change it with <code>{config.budget_env}</code> on
          the server, then restart <code>literate serve</code>.
        </p>
      </fieldset>

      <fieldset className="config-group">
        <legend>
          Databases <span className="count">{ready} of {config.connectors.length} ready</span>
        </legend>
        <ul className="connector-status">
          {config.connectors.map((connector) => (
            <li key={connector.name} className={connector.ready ? "ready" : "missing"}>
              <span className="mark" aria-hidden="true">
                {connector.ready ? "✓" : "–"}
              </span>
              <span>
                <strong>{CONNECTOR_LABEL[connector.name] ?? connector.name}</strong>
                <span className="hint">{connector.ready ? "Ready" : `Skipped: ${connector.reason}`}</span>
              </span>
            </li>
          ))}
        </ul>
        <p className="hint">
          Searches use every ready database. A skipped one is recorded with its reason. Add keys to the
          server's <code>.env</code>, then restart <code>literate serve</code>.
        </p>
      </fieldset>

      <fieldset className="config-group">
        <legend>Approvals</legend>
        {config.auto_approve ? (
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
