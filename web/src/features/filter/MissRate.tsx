// The miss-rate check on the Filter page (SPEC §7 H13-9). The agent excludes most papers without
// a person looking; a person draws a random sample of those, screens them like any other paper,
// and the server estimates from the misses how many relevant papers the screening excluded
// (core/miss_rate.py). Nothing here blocks approval.
import { useState } from "react";
import { api } from "../../api";
import type { MissRateFact } from "./filterView";
import { useCanAct } from "../../access";

const DEFAULT_SAMPLE = 30; // core/miss_rate.py DEFAULT_SAMPLE
const MAX_SAMPLE = 500; // core/miss_rate.py MAX_SAMPLE

interface Props {
  slug: string;
  person: string;
  check: MissRateFact | null;
  /** Papers the agent excluded that no person has decided: what a sample is drawn from. */
  unchecked: number;
  titles: Map<string, string>;
  onOpen: (paperId: string) => void;
  /** Something changed on the server: reload the screening. */
  onChanged: () => void;
  /** Why no sample can be drawn now (the agent is still screening, a blind check is open), if so. */
  blocked?: string | null;
}

const pct = (value: number | null) => (value === null ? "not known" : `${(value * 100).toFixed(1)}%`);

/** "3.4% (95% interval 0.6% to 17.2%)". */
export function withInterval(value: number | null, low: number | null, high: number | null): string {
  return `${pct(value)} (95% interval ${pct(low)} to ${pct(high)})`;
}

export default function MissRate({ slug, person, check, unchecked, titles, onOpen, onChanged, blocked = null }: Props) {
  const [size, setSize] = useState(String(DEFAULT_SAMPLE));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);

  if (check === null && unchecked === 0) return null; // the agent excluded nothing on its own
  const wanted = Number(size);
  const valid = Number.isInteger(wanted) && wanted >= 1 && wanted <= MAX_SAMPLE;

  async function draw() {
    setBusy(true);
    setError(null);
    try {
      await api.startMissRate(slug, person.trim(), wanted);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const drawForm = (label: string) => (
    <p className="miss-rate-draw">
      <label>
        Papers to sample{" "}
        <input type="number" min={1} max={MAX_SAMPLE} value={size} onChange={(e) => setSize(e.target.value)} />
      </label>{" "}
      <button type="button" disabled={!named || busy || !valid || blocked !== null} onClick={() => void draw()}>
        {label}
      </button>{" "}
      {blocked !== null && <span className="hint">{blocked} </span>}
      <span className="hint">
        Drawn at random from the {unchecked === 1 ? "1 paper" : `${unchecked} papers`} the agent excluded that no
        person has decided{wanted > unchecked && valid ? " (all of them)" : ""}.
      </span>
    </p>
  );

  return (
    <section className="blind-check miss-rate" aria-label="Miss-rate check">
      <h2>Miss-rate check</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {check === null ? (
        <>
          <p className="quiet">
            The agent excluded {unchecked === 1 ? "1 paper" : `${unchecked} papers`} that no person has looked at. To
            measure how many relevant papers are among them, screen a random sample yourself: the share you would not
            have excluded gives an estimate of what was missed, and it goes into the methods section. This is optional.
          </p>
          {drawForm("Draw a sample")}
        </>
      ) : (
        <>
          <p className="rounds-progress">
            <strong>
              {check.checked.length} of {check.sample.length}
            </strong>{" "}
            sampled papers checked
            {check.checked.length > 0 && (
              <>
                {" "}
                · <strong>{check.misses.length}</strong> should not have been excluded
              </>
            )}
          </p>
          {check.remaining.length > 0 && (
            <>
              <p className="quiet">
                Decide each of these as you would any paper. You see the agent's reason, so this checks its excludes;
                it is not a blind second screening.
              </p>
              <ul className="rounds-papers">
                {check.remaining.map((id) => (
                  <li key={id}>
                    <button type="button" className="link" onClick={() => onOpen(id)}>
                      {titles.get(id) ?? id}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
          {check.rate !== null && (
            <dl className="miss-rate-result">
              <dt>Estimated share of the agent's excludes that are relevant</dt>
              <dd>{withInterval(check.rate, check.rate_low, check.rate_high)}</dd>
              <dt>Estimated recall of this screening</dt>
              <dd>
                {withInterval(check.recall, check.recall_low, check.recall_high)}
                <span className="hint">
                  {" "}
                  from {check.included + check.found_unsure} relevant papers found and {check.unchecked_excludes} agent
                  excludes still unchecked
                </span>
              </dd>
            </dl>
          )}
          {check.complete && unchecked > 0 && (
            <>
              <p className="quiet">
                A larger sample narrows the interval. A further sample is pooled with {check.draws === 1 ? "this one" : "these"}.
              </p>
              {drawForm("Draw more")}
            </>
          )}
        </>
      )}
    </section>
  );
}
