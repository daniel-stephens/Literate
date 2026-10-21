// Project configuration that comes from the server's environment: the budget and the approval
// mode, with the variable that changes each, and any setting the server needs fixed. The review's
// own choices (its LLM and its databases) have their status bars at the top of the Project page.
import { useEffect, useState } from "react";
import { api, type ApiError, type ServerConfig } from "./api";

const OLD_SERVER =
  "This server does not report its configuration. Update Literate and restart `literate serve` to see it here.";

export default function ProjectConfig({ spent }: { spent: number }) {
  const [server, setServer] = useState<ServerConfig | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  if (server === null) {
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">{error ?? "Loading…"}</p>
      </section>
    );
  }
  const budget = server.budget_usd;
  const share = budget && budget > 0 ? Math.min(1, spent / budget) : 0;

  return (
    <section className="config" aria-labelledby="config-title">
      <div className="config-head">
        <h2 id="config-title">Configuration</h2>
      </div>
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
