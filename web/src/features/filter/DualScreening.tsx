// Independent blind screening in a two-reviewer review (H8-4, contract C6): the person screens
// every paper blind to the agent's verdict, the agent screens independently, and an adjudicator,
// who may be a second named person, settles each disagreement. The server withholds every verdict
// until the person's own decision exists; this page only draws what `GET /dual` gives: the
// disagreements with both sides' reasons, and the phase's agreement, Cohen's kappa, prevalence of
// includes and the agent's recall, all from the agent's decision as it stood before the reveal.
import { useEffect, useState } from "react";
import { useLoadOrder } from "../../data/useLoadOrder";
import { ApiError, api, type DualDisagreement, type DualPhase, type DualState } from "../../api";
import { DECISION_WORDS, kappaWords, type Criterion, type DecisionValue } from "./filterView";
import { OTHER } from "./fulltextView";
import { MAX_REASON } from "./reasonLines";
import { count } from "../../Workbench";

const FULLTEXT = "filter.fulltext";

/** `GET /dual` for the project, reloaded with ``revision``, and why it failed. The state is null
 * until loaded, or from a server without the route (a 404: the review is treated as
 * single-reviewer, and the server still refuses what a blind review may not do). Any other
 * failure is reported, and the last state loaded stays. A load that answers while a later one runs
 * is shown (#887). */
export function useDual(slug: string, revision: number): [DualState | null, string | null] {
  const [state, setState] = useState<DualState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const order = useLoadOrder();
  useEffect(() => {
    // an answer is shown unless a later load's has been, even while a later one runs (#887)
    const { take } = order.start(slug);
    api
      .dual(slug)
      .then((loaded) => {
        if (!take()) return;
        setState(loaded && typeof loaded.dual === "boolean" ? loaded : null);
        setError(null);
      })
      .catch((err: Error) => {
        if (!take()) return;
        if (err instanceof ApiError && err.status === 404) {
          setState(null);
          setError(null);
        } else setError(`Blind screening could not be loaded: ${err.message}`);
      });
  }, [slug, revision, order]);
  return [state, error];
}

/** The phase report of ``stage`` when the review screens blind, else null. */
export function dualPhase(state: DualState | null, stage: string): DualPhase | null {
  if (!state?.dual) return null;
  return state.phases.find((p) => p.stage === stage) ?? null;
}

/** What blind screening still asks for before approval, one line each: the page's "Before you
 * can approve" must not say "Ready" while the panel below says approval waits.
 *
 * ``said`` answers true for a paper the page's own lines already deal with: one it lists as
 * needing a decision, or one the server does not wait for (a report of a linked study that is
 * settled by another report). Such a paper is not listed a second time, nor as work that is not
 * required. ``problem`` is why blind screening could not be read: the page cannot say Ready. */
export function dualBlockers(phase: DualPhase | null, said: (paper: string) => boolean = () => false, problem: string | null = null): string[] {
  if (problem) return ["Blind screening could not be loaded, so what approval waits for is not known: reload the page"];
  if (!phase) return [];
  const open = phase.disagreements.filter((d) => !d.settled).length;
  const missing = phase.without_blind.filter((paper) => !said(paper)).length;
  return [
    missing > 0 && `${count(missing, "paper")} without your blind decision`,
    open > 0 && `${count(open, "disagreement")} to settle (below)`,
  ].filter(Boolean) as string[];
}

const percent = (value: number | null) => (value === null ? "–" : `${Math.round(value * 100)}%`);

/** What the agent's panel says while the server withholds its verdict. */
export function HiddenVerdict() {
  return (
    <div className="blind">
      <p>
        Hidden until you decide. This review screens blind: you decide each paper yourself, and the agent's verdict
        appears once your decision is saved.
      </p>
    </div>
  );
}

export function Disagreements({
  slug,
  person,
  phase,
  titles,
  criteria,
  editable,
  refusal,
  waitsFor,
  onOpen,
  onChanged,
}: {
  slug: string;
  person: string;
  phase: DualPhase;
  titles: Map<string, string>;
  criteria: Criterion[];
  editable: boolean;
  /** The API's message when approving this step was refused, if it was. */
  refusal: string | null;
  /** Whether approval waits for a paper's blind decision; the Full text page leaves out a report
   * settled by its study's link, as the server and its readiness line do (#796). */
  waitsFor?: (paper: string) => boolean;
  onOpen: (id: string) => void;
  onChanged: () => void;
}) {
  const fulltext = phase.stage === FULLTEXT;
  const words = (id: string | undefined) => {
    if (!id || id === "manual") return null;
    if (id === OTHER) return "other reason";
    return id
      .split(",")
      .map((c) => [c, criteria.find((x) => x.id === c)?.text].filter(Boolean).join(" "))
      .join("; ");
  };
  const open = phase.disagreements.filter((d) => !d.settled);
  const missing = phase.without_blind.filter((paper) => waitsFor?.(paper) ?? true).length;
  return (
    <section className="dual" aria-label="Disagreements">
      <h3>Blind screening: you and the agent</h3>
      <p className="hint">
        You decided each paper without seeing the agent's verdict; the agent screened independently. The two are not
        fully independent: a screening guide, if you adopt one, learns from your labels. Where you differ, an
        adjudicator settles it.
      </p>
      <dl className="dual-figures" aria-label="Agreement figures">
        <div>
          <dt>Agreement</dt>
          <dd>
            {percent(phase.agreement)} of {count(phase.pairs, "paper")}
          </dd>
        </div>
        <div>
          <dt>Cohen's κ</dt>
          <dd>{phase.kappa === null ? kappaWords(null) : `${phase.kappa.toFixed(2)}, ${kappaWords(phase.kappa)}`}</dd>
        </div>
        <div>
          <dt>Prevalence of includes</dt>
          <dd>{percent(phase.prevalence)}</dd>
        </div>
        <div>
          <dt>The agent's recall</dt>
          <dd>
            {percent(phase.recall)} of {count(phase.final_includes, "final include")}
          </dd>
        </div>
      </dl>
      {refusal && (
        <div className="error" role="alert">
          <p>
            <strong>Approval was refused.</strong> {refusal}
          </p>
          <p>Decide every paper yourself and settle every disagreement below, then approve again.</p>
        </div>
      )}
      {(missing > 0 || open.length > 0) && (
        <p>
          {[
            missing > 0 && `${count(missing, "paper")} without your blind decision`,
            open.length > 0 && `${count(open.length, "disagreement")} to settle`,
          ]
            .filter(Boolean)
            .join("; ")}
          . Approval waits for both.
        </p>
      )}
      {phase.disagreements.length === 0 ? (
        <p className="quiet">No disagreements yet.</p>
      ) : (
        <ul className="dual-list">
          {phase.disagreements.map((d) => (
            <Disagreement
              key={`${d.paper_id}:${d.adjudication ?? ""}:${d.adjudicated_by ?? ""}`}
              slug={slug}
              person={person}
              stage={phase.stage}
              item={d}
              title={titles.get(d.paper_id) ?? d.paper_id}
              words={words}
              criteria={fulltext ? criteria : null}
              editable={editable}
              onOpen={() => onOpen(d.paper_id)}
              onChanged={onChanged}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function Disagreement({
  slug,
  person,
  stage,
  item,
  title,
  words,
  criteria,
  editable,
  onOpen,
  onChanged,
}: {
  slug: string;
  person: string;
  stage: string;
  item: DualDisagreement;
  title: string;
  words: (id: string | undefined) => string | null;
  /** At full text, the criteria an exclusion picks exactly one of (or "other"); else null. */
  criteria: Criterion[] | null;
  editable: boolean;
  onOpen: () => void;
  onChanged: () => void;
}) {
  const [changing, setChanging] = useState(false);
  const by = person.trim(); // the logged-in account: a second person settles by logging in (H12-3)
  const [decision, setDecision] = useState<"include" | "exclude" | null>(null);
  const [because, setBecause] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const deciding = editable && (!item.settled || changing);
  const needsReason = criteria !== null && decision === "exclude";
  const canSave = by.trim() !== "" && decision !== null && reason.trim() !== "" && (!needsReason || because !== null) && !busy;

  async function save() {
    if (!canSave || decision === null) return;
    setBusy(true);
    setError(null);
    try {
      await api.adjudicate(slug, {
        by: by.trim(),
        stage,
        paper: item.paper_id,
        decision,
        criterion: needsReason ? (because ?? OTHER) : "manual",
        reason: reason.trim(),
      });
      setChanging(false);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const side = (label: string, value: DecisionValue, criterion: string | undefined, why: string | null | undefined) => (
    <p className="verdict-line">
      <span className="hint">{label}</span> <span className={`verdict ${value}`}>{DECISION_WORDS[value]}</span>
      {words(criterion) && <span className="hint">{words(criterion)}</span>}
      {why && <span>{why}</span>}
    </p>
  );

  return (
    <li className="dual-item" aria-label={`Disagreement on ${title}`}>
      <button type="button" className="link" onClick={onOpen}>
        {title}
      </button>
      {side("You, blind:", item.person, item.person_criterion, item.person_reason)}
      {side("The agent, before you saw it:", item.agent, item.agent_criterion, item.agent_reason)}
      {item.settled && item.adjudication && !changing && (
        <div className="decided">
          {side(`Settled by ${item.adjudicated_by}:`, item.adjudication, undefined, item.adjudication_reason)}
          {editable && (
            <button type="button" className="secondary small" onClick={() => setChanging(true)}>
              Change
            </button>
          )}
        </div>
      )}
      {!item.settled && !editable && <p className="quiet">Not settled.</p>}
      {deciding && (
        <form
          className="decide-form"
          aria-label={`Settle ${title}`}
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <p className="hint">Settled as {by}. A second person settles it by logging in as themselves.</p>
          <div className="segmented" role="radiogroup" aria-label="Final decision">
            {(["include", "exclude"] as const).map((value) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={decision === value}
                className={`seg ${value}${decision === value ? " chosen" : ""}`}
                onClick={() => setDecision(value)}
              >
                {DECISION_WORDS[value]}
              </button>
            ))}
          </div>
          {needsReason && criteria && (
            <fieldset className="criteria-pick">
              <legend>Excluded for one reason</legend>
              {[...criteria.map((c) => c.id), OTHER].map((id) => (
                <label key={id}>
                  <input type="radio" name={`because-${item.paper_id}`} checked={because === id} onChange={() => setBecause(id)} />
                  {id === OTHER ? "Other: no protocol criterion covers it" : words(id)}
                </label>
              ))}
            </fieldset>
          )}
          <label className="reason-field">
            Reason
            <textarea
              rows={2}
              maxLength={MAX_REASON}
              value={reason}
              placeholder="Why this is the final decision. It is kept with the adjudication."
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <div className="actions">
            <button type="submit" disabled={!canSave}>
              Settle
            </button>
            {changing && (
              <button type="button" className="secondary" onClick={() => setChanging(false)}>
                Cancel
              </button>
            )}
          </div>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
    </li>
  );
}
