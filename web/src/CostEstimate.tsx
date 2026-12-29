// What an agent run will cost, shown beside its run button before it starts, and the budget
// warnings the server sends while it runs (H13-5). Self-contained: a page mounts it next to a run
// button with the run's name and whether its job is running. An estimate the server cannot give
// (an older server without the route, say) shows nothing: the run button works as before.
import { useEffect, useRef, useState } from "react";
import { api, type CostEstimate as Estimate } from "./api";
import { useProjectEvents } from "./events";

/** A dollar amount: cents, or "under $0.01" for a cost too small to show in cents. */
export function usd(value: number): string {
  if (value > 0 && value < 0.01) return "under $0.01";
  return `$${value.toFixed(2)}`;
}

function range(low: number, high: number): string {
  return low === high ? usd(low) : `${usd(low)} to ${usd(high)}`;
}

/** The warning text of a ``budget.warning`` event's record, or null if it has none. */
export function warningText(data: string | undefined): string | null {
  if (!data) return null;
  try {
    const record = JSON.parse(data) as { data?: { message?: unknown } };
    return typeof record.data?.message === "string" ? record.data.message : null;
  } catch {
    return null;
  }
}

/**
 * The cost of the agent run ``run`` beside its button before it starts (range on the review's
 * model, budget, what is left, whether it fits, other models in a disclosure), and the budget
 * warnings while ``running``; ``size`` for a run that takes one. Renders nothing when the
 * estimate cannot be had.
 */
export function CostEstimate({
  slug,
  run,
  running = false,
  size,
  label = "Cost estimate",
  warnings: showWarnings = true,
  onSettled,
}: {
  slug: string;
  run: string;
  running?: boolean;
  /** The size asked for, for a run that takes one (a model check). */
  size?: number;
  /** The estimate's name for a screen reader, where a page shows more than one. */
  label?: string;
  /** False where another estimate on the page already shows the run's budget warnings. */
  warnings?: boolean;
  /** Called once the estimate has loaded, or could not be had: nothing more will push the page. */
  onSettled?: () => void;
}) {
  const [estimate, setEstimate] = useState<Estimate | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [wasRunning, setWasRunning] = useState(running);
  if (running !== wasRunning) {
    setWasRunning(running);
    if (running) setWarnings([]); // a new run: only its own warnings
  }

  const settled = useRef(onSettled);
  useEffect(() => {
    settled.current = onSettled;
  });

  useEffect(() => {
    if (running) return;
    let live = true;
    api
      .costEstimate(slug, run, size)
      .then((answer) => {
        if (live) setEstimate(answer && Array.isArray(answer.estimates) ? answer : null);
      })
      .catch(() => {
        if (live) setEstimate(null); // no estimate: say nothing rather than show an error
      })
      .finally(() => live && settled.current?.());
    return () => {
      live = false;
    };
  }, [slug, run, running, size]);

  useProjectEvents(slug, (kind, data) => {
    if (kind !== "budget.warning") return;
    const text = warningText(data);
    if (text) setWarnings((seen) => (seen.includes(text) ? seen : [...seen, text]));
  });

  const mine = estimate?.estimates.find((row) => row.configured) ?? null;
  const others = estimate?.estimates.filter((row) => !row.configured) ?? [];
  const items = estimate ? `${estimate.items} ${estimate.unit}${estimate.items === 1 ? "" : "s"}` : "";

  return (
    <div className="cost-estimate">
      {showWarnings && (
        <div role="status" aria-label="Budget warnings during the run">
          {warnings.map((text) => (
            <p key={text} className="warning">
              <strong>Budget warning:</strong> {text}
            </p>
          ))}
        </div>
      )}
      {!running && estimate && (
        <section aria-label={label}>
          <p>
            {mine
              ? `Estimated cost on ${mine.model}: ${range(mine.low_usd, mine.high_usd)} for ${items}.`
              : `No price for the ${estimate.runtime ?? "current"} runtime, so no estimate for ${items}.`}{" "}
            Budget {usd(estimate.budget_usd)}, {usd(estimate.left_usd)} left.
          </p>
          {estimate.fits === "no" && (
            <p role="alert" className="warning">
              <strong>This run does not fit the budget:</strong> even its low estimate is more than the{" "}
              {usd(estimate.left_usd)} left. You can still start it; it stops when the budget runs out.
            </p>
          )}
          {estimate.fits === "maybe" && mine && (
            <p className="warning">
              <strong>It may not fit the budget:</strong> the high estimate is more than the {usd(estimate.left_usd)} left, so
              the run could stop before it ends.
            </p>
          )}
          {others.length > 0 && (
            <details>
              <summary>On other models</summary>
              <ul>
                {others.map((row) => (
                  <li key={row.model}>
                    {row.model}: {range(row.low_usd, row.high_usd)}
                    {row.price_source === "fallback" ? " (no listed price; priced high to be safe)" : ""}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
    </div>
  );
}
