// The blind check on the Filter page (SPEC §7 H3-6b). Once the calibration sample is labelled, 10
// more papers are labelled before the agent's verdict on them is seen; agreement on those alone
// decides whether the agent screens the rest by itself (Cohen's kappa ≥ 0.7). Below it the person
// chooses: another learning round, going ahead with a reason the checklist reports, or deciding the
// rest themselves (DECISIONS 2026-11-18).
import { useState } from "react";
import { api } from "../../api";
import { kappaWords, type BlindCheckFact, type CheckResult } from "./filterView";
import { useJob } from "../../useJob";
import { Working } from "../../PaperUpload";
import { useCanAct, useRunWait, READ_ONLY } from "../../access";

const THRESHOLD = 0.7; // core/holdout.py KAPPA_THRESHOLD
const MAX_REASON = 1000; // core/holdout.py MAX_REASON

interface Props {
  slug: string;
  person: string;
  check: BlindCheckFact;
  /** Paper ids the person has labelled. */
  labelled: Set<string>;
  titles: Map<string, string>;
  onOpen: (paperId: string) => void;
  /** Something changed on the server: reload the screening. */
  onChanged: () => void;
}

export default function BlindCheck({ slug, person, check, labelled, titles, onOpen, onChanged }: Props) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  if (check.status === "none") return null;
  const title = (id: string) => titles.get(id) ?? id;
  const latest = check.latest;

  async function goAhead() {
    setBusy(true);
    setError(null);
    try {
      await api.acceptCheck(slug, person.trim(), reason.trim());
      setReason("");
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="blind-check" aria-label="Blind check">
      <h2>Blind check</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {check.status === "pending" && (
        <>
          <p className="quiet">
            Agreement on the calibration papers flatters the agent: its guide was learned from them. Label these{" "}
            {check.papers.length} papers before you see what the agent says; agreement on them alone decides whether it
            screens the rest by itself (Cohen's kappa at least {THRESHOLD}).
          </p>
          <p className="rounds-progress">
            <strong>
              {check.papers.filter((p) => labelled.has(p)).length} of {check.papers.length}
            </strong>{" "}
            labelled
          </p>
          <ul className="rounds-papers">
            {check.papers
              .filter((p) => !labelled.has(p))
              .map((id) => (
                <li key={id}>
                  <button type="button" className="link" onClick={() => onOpen(id)}>
                    {title(id)}
                  </button>
                </li>
              ))}
          </ul>
        </>
      )}
      {latest && check.status !== "pending" && <Result result={latest} />}
      {check.status === "failed" && (
        <div className="check-choices">
          <p>Choose how to go on:</p>
          <ol>
            <li>
              <strong>Another learning round.</strong> Label 5 more papers where the agent is least sure, draft and adopt
              a new guide, then a fresh check on 10 new papers.{" "}
              {jobId !== null ? (
                <Working text="The filter agent is choosing the next round…" />
              ) : (
                <button
                  type="button"
                  className="secondary"
                  disabled={runWait !== null}
                  title={runWait ?? undefined}
                  onClick={() => {
                    setError(null);
                    api
                      .startRound(slug)
                      .then((job) => setJobId(job.job_id))
                      .catch((err: Error) => setError(err.message));
                  }}
                >
                  Start another round
                </button>
              )}
            </li>
            <li>
              <strong>Go ahead with the agent.</strong> Say why; the reason is reported in the PRISMA-ScR checklist.
              <textarea
                aria-label="Why you go ahead"
                rows={2}
                maxLength={MAX_REASON}
                value={reason}
                placeholder="For example: the check papers were all borderline; every agent exclusion will be checked."
                onChange={(e) => setReason(e.target.value)}
              />
              <button type="button" disabled={!named || busy || reason.trim() === ""} onClick={() => void goAhead()}>
                Go ahead with this reason
              </button>
              {!named && <span className="hint"> {READ_ONLY}</span>}
            </li>
            <li>
              <strong>Screen the rest yourself.</strong> Decide each paper in the queue, then submit the screening.
            </li>
          </ol>
        </div>
      )}
    </section>
  );
}

function Result({ result }: { result: CheckResult }) {
  const kappa = result.kappa === null ? "undefined" : result.kappa.toFixed(2);
  const agreement = result.agreement === null ? "-" : `${Math.round(result.agreement * 100)}%`;
  return (
    <p>
      On {result.n} papers labelled before the agent's verdict was seen: agreement {agreement}, Cohen's κ {kappa}
      {result.kappa !== null ? ` (${kappaWords(result.kappa)})` : ""}.{" "}
      {result.passed ? (
        <strong>At or above {THRESHOLD}: the agent screens the rest by itself.</strong>
      ) : result.accepted ? (
        <>
          <strong>Below {THRESHOLD}; you went ahead:</strong> {sentence(result.accepted)} Run the filter again to
          screen the rest.
        </>
      ) : (
        <strong>Below {THRESHOLD}: the agent does not screen the rest by itself.</strong>
      )}
    </p>
  );
}

/** ``text`` ending in a full stop (or other closing mark), so the next sentence does not run on. */
export function sentence(text: string): string {
  const clean = text.trim();
  return /[.!?…]$/.test(clean) ? clean : `${clean}.`;
}

