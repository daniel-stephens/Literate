// The Synthesis page (SPEC §3.8, H5-13): run the synthesis agent from the web, see why a run
// stopped, and read the report the decision dock signs off. The exports are listed below it by
// ReportsPanel. A report on disk is not always the current draft: after the review goes back, the
// newest report predates it and is labelled as earlier. On a systematic review the report is the
// first of four tabs (#1030): its synthesis plan and certainty table (H8-6b) and its registration,
// funding and competing interests (H8-13) are the others. The report waits for an approved plan.
import { useState } from "react";
import { api, type Citation, type ProjectStatus, type SynthesisPlanView } from "../../api";
import { useLoad } from "../../data/useLoad";
import LoadingWork from "../../components/LoadingWork";
import Tabs, { TabPanel, tabId } from "../../components/Tabs";
import CertaintyPanel from "./CertaintyPanel";
import ReportDocument from "./ReportDocument";
import ReportingDetails from "./ReportingDetails";
import SynthesisPlanPanel, { outdated } from "./SynthesisPlanPanel";
import { CostEstimate } from "../../CostEstimate";
import { useJob } from "../../useJob";
import { useCanAct, useRunWait, READ_ONLY } from "../../access";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped when the project changes, so the report reloads. */
  revision: number;
  onChanged: () => void;
}

const PREFIX = "synthesis"; // starts the tabs' element ids
const RUNNABLE = new Set(["not_started", "sent_back", "failed"]);

export default function SynthesisPage({ slug, person, status, revision, onChanged }: Props) {
  // both loaded again when the review changes (`revision`), with the page on screen meanwhile
  const report = useLoad(`synthesis-draft:${slug}`, () => api.draft(slug, "synthesis"), { revision });
  const draft = report.data;
  // kept apart from the page's error: a scoping review never needed this request
  const planned = useLoad(`synthesis-plan:${slug}`, () => api.synthesisPlan(slug), { revision });
  const plan = planned.data;
  const planError = planned.error;
  const [jobId, setJobId] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null); // a run that did not start or stopped
  const error = failed ?? report.error;
  const [estimatedFor, setEstimatedFor] = useState<string | null>(null); // the review whose cost estimate has loaded
  const [drawnFor, setDrawnFor] = useState<string | null>(null); // the review whose report has been on screen
  const [tab, setTab] = useState<{ slug: string; id: string } | null>(null);

  const current = status.checkpoint === "synthesis";
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const running = jobId !== null || (current && status.status === "drafting");

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setFailed(message);
    onChanged();
  });

  async function run() {
    setFailed(null);
    try {
      setJobId((await api.run(slug, "synthesis")).job_id);
      onChanged(); // the status is drafting now
    } catch (err) {
      setFailed((err as Error).message);
    }
  }

  const version = typeof draft?.version === "number" ? draft.version : null;
  const text = typeof draft?.text === "string" ? draft.text : null;
  const citations = Array.isArray(draft?.citations) ? (draft.citations as Citation[]) : [];
  const canRun = current && RUNNABLE.has(status.status);
  const showRun = canRun || (current && running);
  const systematic = plan?.quality_scoring === true;
  const blocked = systematic ? plan.blocked : null;

  // Drawn once, or a late answer would push down what the person is reading (#964). A load that
  // failed counts too: its error is shown, and the rest of the page.
  const ready = (draft !== null || report.error !== null) && (plan !== null || planError !== null);
  // the estimate stands above an earlier report, so it comes first (#975); a report already on
  // screen stays there when it is sent back, with its open sections and the person's place
  const estimated = !showRun || estimatedFor === slug || drawnFor === slug;
  if (ready && text !== null && !running && estimated && drawnFor !== slug) setDrawnFor(slug);

  // The report first; the plan while there is none and the plan holds it back. The tab the page
  // opened on is kept, not worked out again, or approving the plan would take the person off it (#1030).
  if (ready && tab?.slug !== slug) setTab({ slug, id: text === null && blocked !== null ? "plan" : "report" });
  const selected = tab?.slug === slug ? tab.id : "report";

  function goToPlan() {
    setTab({ slug, id: "plan" });
    document.getElementById(tabId(PREFIX, "plan"))?.focus(); // the button pressed is hidden now
  }

  const reportPart = (
    <>
      {showRun && (
        <section className="screen-controls" aria-label="Writing the report">
          <div className="actions">
            <button type="button" disabled={!named || running || blocked !== null || runWait !== null}
              title={runWait ?? undefined}
              onClick={() => void run()}
            >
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
          {!named && <p className="hint">{READ_ONLY}</p>}
          {blocked !== null && !running && (
            <p className="hint" data-testid="synthesis-blocked">
              The report waits for the synthesis plan: {blocked}.{" "}
              <button type="button" className="link" onClick={goToPlan}>
                Go to the plan
              </button>
            </p>
          )}
        </section>
      )}
      {showRun && <CostEstimate slug={slug} run="synthesis" running={running} onSettled={() => setEstimatedFor(slug)} />}

      {running && (
        <div className="skeleton tall" aria-label="The agent is writing the report">
          <span />
          <span />
          <span />
          <span />
        </div>
      )}

      {version !== null && text !== null && !running && !estimated && <LoadingWork text="Loading the report…" />}
      {version !== null && text !== null && !running && estimated && (
        <>
          {current && status.status !== "awaiting_review" && (
            <p className="doc-note earlier" data-testid="earlier-report">
              {earlierNote(status.status, version)}
            </p>
          )}
          <ReportDocument slug={slug} version={version} text={text} citations={citations} />
        </>
      )}
    </>
  );

  return (
    <>
      {!ready && <LoadingWork text="Loading the synthesis…" />}
      {/* hidden, not left out, so that its parts load meanwhile */}
      <div className="synthesis-page" hidden={!ready}>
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
        {systematic ? (
          <>
            <Tabs
              label="Synthesis"
              prefix={PREFIX}
              tabs={[
                { id: "report", label: version === null ? "Report" : `Report v${version}` },
                { id: "plan", label: withState("Plan", status.done ? null : planState(plan)) },
                { id: "certainty", label: withState("Certainty", status.done ? null : certaintyState(plan)) },
                { id: "details", label: "Reporting details" },
              ]}
              selected={selected}
              onSelect={(id) => setTab({ slug, id })}
            />
            <TabPanel prefix={PREFIX} id="report" selected={selected}>
              {reportPart}
            </TabPanel>
            <TabPanel prefix={PREFIX} id="plan" selected={selected}>
              <SynthesisPlanPanel slug={slug} person={person} view={plan} closed={status.done} onChanged={onChanged} />
            </TabPanel>
            <TabPanel prefix={PREFIX} id="certainty" selected={selected}>
              <CertaintyPanel slug={slug} person={person} view={plan} closed={status.done} onChanged={onChanged} />
            </TabPanel>
            <TabPanel prefix={PREFIX} id="details" selected={selected}>
              <ReportingDetails slug={slug} person={person} />
            </TabPanel>
          </>
        ) : (
          reportPart
        )}
      </div>
    </>
  );
}

const withState = (label: string, state: string | null) => (state === null ? label : `${label} · ${state}`);

/** What the plan waits for, or that it is approved. */
function planState(view: SynthesisPlanView): string {
  if (view.latest === null) return "to draft";
  if (view.approved?.version !== view.latest.version) return "to approve";
  return outdated(view) ? "to draft again" : "approved";
}

/** Whether certainty is rated under the approved plan; null before there is one that fits. */
function certaintyState(view: SynthesisPlanView): string | null {
  const { approved, certainty } = view;
  if (approved === null || outdated(view)) return null;
  if (certainty === null) return "to rate";
  return certainty.plan_version === approved.version ? "rated" : "to rate again";
}

/** What the newest report on disk is, when it is not the draft waiting for a decision. */
function earlierNote(stageStatus: ProjectStatus["status"], version: number): string {
  if (stageStatus === "sent_back") return `Report v${version}, the one you sent back. The next run writes v${version + 1}.`;
  if (stageStatus === "failed") return `Report v${version} is the newest on disk; the last run stopped before it was ready for your decision.`;
  return `Report v${version} was written before the review changed. Write a new report to include the latest answers.`;
}
