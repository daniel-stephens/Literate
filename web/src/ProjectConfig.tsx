// Project configuration: the review's budget, which the person can change here up to the server's
// ceiling, and a warning when the server lets stages advance without a person (auto-approve). The
// review's other choices (its LLM and its databases) have their status bars at the top of the page.
import { useEffect, useRef, useState } from "react";
import { api, type ApiError, type ServerConfig } from "./api";
import { announceConfig, DEFAULTS, useReviewConfig } from "./reviewConfig";

const OLD_SERVER =
  "This server does not report its configuration. Update Literate and restart `literate serve` to see it here.";

const usd = (value: number) => `$${value.toFixed(2)}`;

/** ``budget`` false shows only the server's warnings (auto-approve, settings to fix), or nothing. */
export default function ProjectConfig({
  slug,
  person,
  spent,
  budget: showBudget = true,
}: {
  slug: string;
  person: string;
  spent: number;
  budget?: boolean;
}) {
  const [server, setServer] = useState<ServerConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [changing, setChanging] = useState(false);
  const { config, error: configError } = useReviewConfig(slug);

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
    if (!showBudget) return null;
    return (
      <section className="config">
        <h2>Configuration</h2>
        <p className="quiet">{error ?? "Loading…"}</p>
      </section>
    );
  }
  const ceiling = server.budget_usd;
  const own = config?.budget_usd ?? null;
  // the review's own budget, never above the server's ceiling (which may have been lowered since)
  const budget = ceiling === null ? null : own === null ? ceiling : Math.min(own, ceiling);
  const share = budget && budget > 0 ? Math.min(1, spent / budget) : 0;

  if (!showBudget && server.problems.length === 0 && !server.auto_approve) return null;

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
      {server.auto_approve && (
        <p className="error" role="alert">
          Auto-approve is on (<code>LITERATE_AUTO_APPROVE=1</code>). Stages can advance without a person. It is meant
          for the evaluation run only.
        </p>
      )}
      {showBudget && (
      <fieldset className="config-group">
        <legend>Budget</legend>
        {budget === null ? (
          <p className="quiet">The budget is not set correctly on the server.</p>
        ) : (
          <>
            <p className="budget-line">
              <strong>{usd(spent)}</strong> of {usd(budget)} spent on this review
              <span className="quiet">{own === null ? " · the server's default" : " · set for this review"}</span>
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
        <div className="budget-foot">
          <p className="hint">
            A call that would pass the budget is refused.
            {ceiling !== null && ` A review can have up to ${usd(ceiling)} on this server.`}
            {configError && ` ${configError}`}
          </p>
          <button
            type="button"
            className="secondary small"
            disabled={ceiling === null || config === null}
            onClick={() => setChanging(true)}
          >
            Change budget…
          </button>
        </div>
      </fieldset>
      )}
      {showBudget && changing && config !== null && ceiling !== null && (
        <BudgetModal
          slug={slug}
          person={person}
          own={own}
          ceiling={ceiling}
          spent={spent}
          onClose={() => setChanging(false)}
          save={(budget_usd) => api.saveReviewConfig(slug, person.trim(), { ...DEFAULTS, ...config, budget_usd })}
        />
      )}
    </section>
  );
}

/** The dialog that sets the review's budget: an amount between what it has spent and the ceiling. */
function BudgetModal({
  slug,
  person,
  own,
  ceiling,
  spent,
  onClose,
  save,
}: {
  slug: string;
  person: string;
  own: number | null;
  ceiling: number;
  spent: number;
  onClose: () => void;
  save: (budget: number | null) => ReturnType<typeof api.saveReviewConfig>;
}) {
  const [amount, setAmount] = useState(String(own ?? ceiling));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const named = person.trim() !== "";
  const value = Number(amount);
  const problem =
    amount.trim() === "" || !Number.isFinite(value) || value < 0
      ? "Enter an amount in dollars."
      : value > ceiling
        ? `The most a review can have on this server is ${usd(ceiling)}.`
        : value < spent
          ? `This review has already spent ${usd(spent)}.`
          : null;

  useEffect(() => {
    input.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function submit(budget: number | null) {
    setSaving(true);
    setError(null);
    try {
      announceConfig(slug, await save(budget));
      onClose();
    } catch (err) {
      setError((err as ApiError).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="budget-modal-title"
        onClick={(event) => event.stopPropagation()}
        onSubmit={(event) => {
          event.preventDefault();
          if (problem === null) void submit(value);
        }}
      >
        <h2 id="budget-modal-title">Budget for this review</h2>
        <p className="hint">
          Calls to a cloud model stop before they would pass it; a local model is free.{" "}
          {spent > ceiling
            ? `This review has spent ${usd(spent)}, more than this server's most (${usd(ceiling)}), so no new budget can be set; it stays at the server's ${usd(ceiling)}.`
            : `Between ${usd(spent)} (spent so far) and ${usd(ceiling)} (this server's most).`}
        </p>
        {!named && <p className="error">Enter your name above to change the budget.</p>}
        <label className="budget-amount">
          <span>Budget (USD)</span>
          <input
            ref={input}
            type="number"
            inputMode="decimal"
            min={0}
            step="0.5"
            value={amount}
            disabled={spent > ceiling}
            aria-invalid={problem !== null}
            onChange={(event) => setAmount(event.target.value)}
          />
        </label>
        {problem && <p className="hint">{problem}</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="modal-actions">
          {own !== null && (
            <button type="button" className="secondary" disabled={!named || saving} onClick={() => void submit(null)}>
              Use the server's default ({usd(ceiling)})
            </button>
          )}
          <span className="spacer" />
          <button type="button" className="secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" disabled={!named || saving || problem !== null}>
            {saving ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
    </div>
  );
}
