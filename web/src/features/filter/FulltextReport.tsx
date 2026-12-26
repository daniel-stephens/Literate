// One report at full text (H8-3): the agent's verdict with its one reason, and the person's
// decision. An exclusion names exactly one reason, a protocol criterion or "other" in words
// (PRISMA 2020 item 16b); a report marked not retrieved is never assessed, so it has no form.
import { useState, type ReactNode } from "react";
import { cannot } from "../../access";
import { HiddenVerdict } from "./DualScreening";
import { DECISION_WORDS, VERDICT_WORDS, type Criterion, type DecisionValue } from "./filterView";
import { OTHER, type FulltextRow } from "./fulltextView";
import { MAX_REASON } from "./reasonLines";

export default function FulltextReport({
  row,
  criteria,
  reasonWords,
  editable,
  named,
  busy,
  onOpen,
  onDecide,
  onAgree,
  blindAll = false,
  withheld = false,
  children,
}: {
  row: FulltextRow;
  criteria: Criterion[];
  reasonWords: (id: string) => string;
  editable: boolean;
  named: boolean;
  busy: boolean;
  onOpen: () => void;
  onDecide: (decision: DecisionValue, criterion: string, reason: string) => void;
  onAgree: () => void;
  /** A two-reviewer review: the person decides blind, so there is no one-click agreement (H8-4). */
  blindAll?: boolean;
  /** The server withholds the agent's verdict on this report until the person decides. */
  withheld?: boolean;
  /** The report's retrieval and study, between its head and the agent's verdict. */
  children?: ReactNode;
}) {
  const [changing, setChanging] = useState(false);
  const [decision, setDecision] = useState<DecisionValue | null>(null);
  const [because, setBecause] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  const gone = row.retrieval === "not_retrieved";
  const deciding = editable && !gone && (row.person === null || changing);
  const canAgree = editable && !blindAll && !gone && row.agent !== null && row.agent.criterion !== "unscreened" && row.person === null;
  const canSave =
    named && !busy && decision !== null && reason.trim() !== "" && (decision !== "exclude" || because !== null);
  const text = (id: string) => criteria.find((c) => c.id === id)?.text ?? null;

  function choose(value: DecisionValue) {
    setDecision(value);
    // the agent's reason, if it is still one of the protocol's (an amendment may have dropped it)
    const agents = row.agent?.decision === "exclude" ? row.agent.criterion : null;
    const valid = agents !== null && (agents === OTHER || criteria.some((c) => c.id === agents));
    setBecause(value === "exclude" && valid ? agents : null);
  }

  return (
    <section className="screen-panel" aria-label={`Full text of ${row.paper.title}`}>
      <header className="screen-head">
        <div>
          <h2>{row.paper.title}</h2>
          <p className="hint">{[row.paper.year, row.paper.venue].filter(Boolean).join(" · ")}</p>
        </div>
        <button type="button" className="secondary small" onClick={onOpen}>
          Open paper
        </button>
      </header>

      {children}

      <section className="agent-verdict" aria-label="The agent's full-text screening">
        <h3>The agent</h3>
        {row.agent === null && withheld ? (
          <HiddenVerdict />
        ) : row.agent === null ? (
          <p className="quiet">The agent has not read this report yet.</p>
        ) : (
          <>
            <p className="verdict-line">
              <span className={`verdict ${row.agent.decision}`}>{DECISION_WORDS[row.agent.decision]}</span>
              {row.agent.decision === "exclude" && <span className="hint">Reason: {reasonWords(row.agent.criterion)}</span>}
              <span className="hint">{Math.round(row.agent.confidence * 100)}% confident</span>
            </p>
            <p>{row.agent.reason}</p>
            {row.agent.checks.length > 0 && (
              <ul className="hint">
                {row.agent.checks.map((c) => (
                  <li key={c.id}>
                    <span className="crit-id">{c.id}</span> {VERDICT_WORDS[c.verdict]}: {c.reason}
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>

      <section className="my-decision" aria-label="Your decision">
        <h3>Your decision</h3>
        {row.person && !changing && (
          <div className="decided">
            <p className="verdict-line">
              <span className={`verdict ${row.person.decision} mine`}>{DECISION_WORDS[row.person.decision]}</span>
              <span className="hint">
                {row.person.decision === "exclude" ? `Reason: ${reasonWords(row.person.criterion)} · ` : ""}by {row.person.by}
              </span>
            </p>
            <p>{row.person.reason}</p>
            {editable && !gone && (
              <button type="button" className="secondary small" onClick={() => setChanging(true)}>
                Change
              </button>
            )}
          </div>
        )}
        {!gone && !deciding && row.person === null && <p className="quiet">No decision by a person.</p>}
        {deciding && (
          <form
            className="decide-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (canSave && decision) onDecide(decision, decision === "exclude" ? (because ?? OTHER) : "manual", reason.trim());
            }}
          >
            <div className="segmented" role="radiogroup" aria-label="Decision">
              {(["include", "exclude", "unsure"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={decision === value}
                  className={`seg ${value}${decision === value ? " chosen" : ""}`}
                  onClick={() => choose(value)}
                >
                  {DECISION_WORDS[value]}
                </button>
              ))}
            </div>
            {decision === "exclude" && (
              <fieldset className="criteria-pick">
                <legend>Excluded for one reason</legend>
                {[...criteria.map((c) => c.id), OTHER].map((id) => (
                  <label key={id}>
                    <input type="radio" name="because" checked={because === id} onChange={() => setBecause(id)} />
                    {id === OTHER ? (
                      "Other: no protocol criterion covers it"
                    ) : (
                      <>
                        <span className="crit-id">{id}</span> {text(id)}
                      </>
                    )}
                  </label>
                ))}
              </fieldset>
            )}
            <label className="reason-field">
              {decision === "exclude" && because === OTHER ? "The reason, in words" : "Reason"}
              <textarea
                rows={2}
                maxLength={MAX_REASON}
                value={reason}
                placeholder="Why, in a sentence. It is kept with the decision for the audit trail."
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <div className="actions">
              <button type="submit" disabled={!canSave}>
                Save decision
              </button>
              {canAgree && (
                <button type="button" className="secondary" disabled={!named || busy} onClick={onAgree}>
                  Agree with the agent
                </button>
              )}
              {changing && (
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    setChanging(false);
                    setDecision(null);
                    setBecause(null);
                    setReason("");
                  }}
                >
                  Cancel
                </button>
              )}
            </div>
            {!named && <p className="hint">{cannot("record decisions")}</p>}
          </form>
        )}
      </section>
    </section>
  );
}
