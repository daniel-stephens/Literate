// The Synthesis page (SPEC §3.8, H5-13): run the synthesis agent from the web, see why a run
// stopped, and read the report the decision dock signs off. The exports are listed below it by
// ReportsPanel. A report on disk is not always the current draft: after the review goes back, the
// newest report predates it and is labelled as earlier. A systematic review (H8-6b) shows its
// synthesis plan and certainty table first, then its registration, funding and competing
// interests (H8-13); the report waits for an approved plan.
import { useEffect, useState } from "react";
import { api, type Citation, type Draft, type ProjectStatus, type SynthesisPlanView } from "./api";
import CertaintyPanel from "./CertaintyPanel";
import ReportDocument from "./ReportDocument";
import ReportingDetails from "./ReportingDetails";
import SynthesisPlanPanel from "./SynthesisPlanPanel";
import { CostEstimate } from "./CostEstimate";
import { useJob } from "./useJob";
import { useCanAct } from "./access";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped when the project changes, so the report reloads. */
  revision: number;
  onChanged: () => void;
}

const RUNNABLE = new Set(["not_started", "sent_back", "failed"]);

export default function SynthesisPage({ slug, person, status, revision, onChanged }: Props) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [plan, setPlan] = useState<SynthesisPlanView | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);

  const current = status.checkpoint === "synthesis";
  const named = useCanAct(person);
  const running = jobId !== null || (current && status.status === "drafting");

  useEffect(() => {
    let live = true;
    api
      .draft(slug, "synthesis")
      .then((loaded) => live && setDraft(loaded))
      .catch((err: Error) => live && setError(err.message));
    api
      .synthesisPlan(slug)
      .then((loaded) => {
        if (live) {
          setPlan(loaded);
          setPlanError(null);
        }
      })
      // kept apart from the page's error: a scoping review never needed this request
      .catch((err: Error) => live && setPlanError(err.message));
    return () => {
      live = false;
    };
  }, [slug, revision]);

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    onChanged();
  });

  async function run() {
    setError(null);
    try {
      setJobId((await api.run(slug, "synthesis")).job_id);
      onChanged(); // the status is drafting now
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const version = typeof draft?.version === "number" ? draft.version : null;
  const text = typeof draft?.text === "string" ? draft.text : null;
  const citations = Array.isArray(draft?.citations) ? (draft.citations as Citation[]) : [];
  const canRun = current && RUNNABLE.has(status.status);
  const showRun = canRun || (current && running);
  const systematic = plan?.quality_scoring === true;
  const blocked = systematic ? plan.blocked : null;

  return (
    <div className="synthesis-page">
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {current && status.status === "failed" && status.failure_reason && !error && (
        <p className="error" role="alert">
          The last run stopped: {status.failure_reason}
        </p>
      )}

      {planError && status.review_type !== "scoping" && (
        <p className="error" role="alert">
          Could not load the synthesis plan: {planError}
        </p>
      )}
      {systematic && (
        <>
          <SynthesisPlanPanel slug={slug} person={person} view={plan} closed={status.done} onChanged={onChanged} />
          <CertaintyPanel slug={slug} person={person} view={plan} closed={status.done} onChanged={onChanged} />
          <ReportingDetails slug={slug} person={person} />
        </>
      )}

      {showRun && (
        <section className="screen-controls" aria-label="Writing the report">
          <div className="actions">
            <button type="button" disabled={!named || running || blocked !== null} onClick={() => void run()}>
              {running
                ? "Writing the report…"
                : status.status === "sent_back"
                  ? "Run again with your notes"
                  : status.status === "failed"
                    ? "Run again"
                    : version === null
                      ? "Write the report"
                      : "Write a new report"}
            </button>
          </div>
          {!named && <p className="hint">Enter your name above first.</p>}
          {blocked !== null && !running && (
            <p className="hint" data-testid="synthesis-blocked">
              The report waits for the synthesis plan: {blocked}.
            </p>
          )}
        </section>
      )}
      {showRun && <CostEstimate slug={slug} run="synthesis" running={running} />}

      {running && (
        <div className="skeleton tall" aria-label="The agent is writing the report">
          <span />
          <span />
          <span />
          <span />
        </div>
      )}

      {version !== null && text !== null && !running && (
        <>
          {current && status.status !== "awaiting_review" && (
            <p className="doc-note earlier" data-testid="earlier-report">
              {earlierNote(status.status, version)}
            </p>
          )}
          <ReportDocument slug={slug} version={version} text={text} citations={citations} />
        </>
      )}
    </div>
  );
}

/** What the newest report on disk is, when it is not the draft waiting for a decision. */
function earlierNote(stageStatus: ProjectStatus["status"], version: number): string {
  if (stageStatus === "sent_back") return `Report v${version}, the one you sent back. The next run writes v${version + 1}.`;
  if (stageStatus === "failed") return `Report v${version} is the newest on disk; the last run stopped before it was ready for your decision.`;
  return `Report v${version} was written before the review changed. Write a new report to include the latest answers.`;
}
