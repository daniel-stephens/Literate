// The review's progress in the facts band (redesign step 6, #1020): library → screened → full text →
// included → reviewed → appraised → report, from GET /flow (#965) only. A count the server leaves
// null (a verdict the person may not see yet, or a step not reached) is never shown as a number.
// On a phone the strip folds to one line: the step in hand and what is left (flow.css).
import { useState } from "react";
import { createPortal } from "react-dom";
import { api, type ReviewFlow } from "../../api";
import { useProjectLoad } from "../../data/useLoad";
import FlowPanel from "./FlowPanel";
import "./flow.css";

/** Where a step stands against the review's checkpoint. */
export type StepState = "done" | "here" | "ahead";

/** One step of the strip: its words, and for the phone line, what is left in it. */
export interface Step {
  key: "screened" | "fulltext" | "included" | "reviewed" | "appraised" | "report";
  text: string;
  state: StepState;
  /** How many are left in the step, when the gate or the counts say; null when nothing is said. */
  left: number | null;
}

/** The checkpoints the strip follows, in order; anything before them (project to gather) is -1. */
const ORDER = ["filter", "filter.fulltext", "review", "appraisal", "synthesis"];

function position(checkpoint: string): number {
  if (checkpoint === "done") return ORDER.length;
  return ORDER.indexOf(checkpoint);
}

function stateOf(step: string, checkpoint: string): StepState {
  const at = position(checkpoint);
  const it = ORDER.indexOf(step);
  return at > it ? "done" : at === it ? "here" : "ahead";
}

/** A step's name while it is ahead. */
const AHEAD: Record<Step["key"], string> = {
  screened: "screening",
  fulltext: "full text",
  included: "included",
  reviewed: "review",
  appraised: "appraisal",
  report: "report",
};

const REPORT_WORDS: Record<ReviewFlow["report"]["state"], (version: number | null) => string> = {
  not_started: () => "report",
  drafting: () => "report drafting",
  awaiting_review: (v) => (v === null ? "report to check" : `report v${v} to check`),
  failed: () => "report failed",
  signed_off: (v) => (v === null ? "report signed off" : `report v${v} signed off`),
};

/**
 * The strip's steps for `flow` at `checkpoint`. Steps behind and the one in hand show their counts;
 * of the steps ahead only the next is named, so the band stays one row. A step whose count is null
 * is named without a number, or left out, never shown as 0. `checkpoints` are the review's own
 * (no full text or appraisal in a scoping review).
 */
export function stripSteps(flow: ReviewFlow, checkpoint: string, checkpoints: string[]): Step[] {
  const steps: Step[] = [];
  const ta = flow.title_abstract;
  const library = flow.library.count;
  steps.push({
    key: "screened",
    text: ta.left.count > 0 ? `${ta.screened.count} of ${library} screened` : `${ta.screened.count} screened`,
    state: stateOf("filter", checkpoint),
    left: ta.left.count,
  });
  if (checkpoints.includes("filter.fulltext")) {
    const ft = flow.full_text;
    steps.push({
      key: "fulltext",
      text:
        ft === null || ft.sought.count === 0
          ? "full text"
          : ft.left.count > 0
            ? `${ft.read.count} of ${ft.sought.count} read in full`
            : `${ft.read.count} read in full`,
      state: stateOf("filter.fulltext", checkpoint),
      left: ft === null ? null : ft.left.count,
    });
  }
  // included: not a step of its own, but the set the rest works on; done once screening is approved
  const screeningOver = position(checkpoint) >= ORDER.indexOf("review");
  steps.push({
    key: "included",
    text: flow.included === null ? "included" : `${flow.included.count} included`,
    state: screeningOver ? "done" : "ahead",
    left: null,
  });
  const review = flow.review;
  // what is left in review: papers the agent has not answered and papers a person must check, once
  const reviewLeft = review === null ? null : new Set([...review.left_to_answer.ids, ...review.left_to_check.ids]).size;
  steps.push({
    key: "reviewed",
    text:
      review === null || review.papers === 0
        ? "review"
        : review.checks === "spot"
          ? // a spot check is done only once every paper has a final answer, the agent has answered
            // them all (the calibration needs it), and the sample is checked. "Answered" counts
            // final answers, a person's included, so it agrees with what is left (#1023 R2-1)
            review.left_to_answer.count > 0 || review.answered.count < review.papers
            ? `${review.papers - review.left_to_answer.count} of ${review.papers} answered`
            : review.left_to_check.count > 0
              ? `spot check: ${review.left_to_check.count} to check`
              : "spot check done"
          : `${review.checked.count} of ${review.papers} reviewed`,
    state: stateOf("review", checkpoint),
    left: reviewLeft,
  });
  if (checkpoints.includes("appraisal")) {
    const appraisal = flow.appraisal;
    steps.push({
      key: "appraised",
      text:
        appraisal === null || appraisal.studies === 0
          ? "appraisal"
          : `${appraisal.confirmed.count} of ${appraisal.studies} appraised`,
      state: stateOf("appraisal", checkpoint),
      // studies left: judged ones to confirm, and those not judged yet
      left: appraisal === null ? null : appraisal.left_to_confirm.count + appraisal.not_judged.count,
    });
  }
  steps.push({
    key: "report",
    text: REPORT_WORDS[flow.report.state](flow.report.version),
    state: flow.report.state === "signed_off" ? "done" : stateOf("synthesis", checkpoint),
    left: null,
  });
  // of the steps ahead only the next is shown, by its name alone: the server sends counts for steps
  // not reached (full text during Filter, appraisal from Review on), all of them 0
  const next = steps.findIndex((s) => s.state === "ahead");
  const shown = next === -1 ? steps : steps.filter((s, i) => s.state !== "ahead" || i === next);
  return shown.map((s) => (s.state === "ahead" ? { ...s, text: AHEAD[s.key], left: null } : s));
}

/** The phone's one line: the step in hand (else the last one done) and what is left in it. */
export function shortLine(steps: Step[], papers: number): string {
  const here = steps.find((s) => s.state === "here") ?? [...steps].reverse().find((s) => s.state === "done");
  if (!here) return `${papers} ${papers === 1 ? "paper" : "papers"}`;
  const text = here.text.charAt(0).toUpperCase() + here.text.slice(1);
  return here.state === "here" && here.left !== null && here.left > 0
    ? `${text} · ${here.left} left`
    : text;
}

interface Props {
  slug: string;
  /** The library's size from the project status: the band's "N papers", shown before /flow answers. */
  papers: number;
  checkpoint: string;
  checkpoints: string[];
  /** Bumped by the page after a person's own action: read again. */
  revision: number;
}

/** Whether an answer has the counts the strip reads: an older server without /flow, or one that
 * answers something else, leaves the band at "N papers" instead of breaking the page. */
export function isFlow(data: unknown): data is ReviewFlow {
  const flow = data as Partial<ReviewFlow> | null;
  return (
    typeof flow?.library?.count === "number" &&
    typeof flow.title_abstract?.screened?.count === "number" &&
    typeof flow.title_abstract.left?.count === "number" &&
    typeof flow.report?.state === "string"
  );
}

/** `text` with its numbers in bold: the band's numbers stand out, its words stay quiet. */
function emphasised(text: string) {
  return text.split(/(\d+)/).map((part, i) => (i % 2 === 1 ? <b key={i}>{part}</b> : part));
}

/** Events after which the counts may have moved. */
const MOVES = new Set(["stage.approve", "stage.submit", "stage.send_back", "stage.fail", "job.done", "job.failed", "agent.run"]);

/** The progress strip. "N papers" stays its first item, as exact text: the band always said it. */
export default function ProgressStrip({ slug, papers, checkpoint, checkpoints, revision }: Props) {
  const [open, setOpen] = useState(false);
  const flow = useProjectLoad(slug, "flow", () => api.flow(slug), {
    revision: `${checkpoint}:${revision}`,
    on: (kind) => MOVES.has(kind),
  });
  // one text node: "N papers" is read as exact text (`expectPlace`, and the tests of the band)
  const library = <span className="flow-library">{`${papers} ${papers === 1 ? "paper" : "papers"}`}</span>;
  // before screening there is nothing past the library to show
  if (!isFlow(flow.data) || position(checkpoint) === -1) {
    return (
      <span className="flow-strip" role="group" aria-label="Papers at each step">
        {library}
      </span>
    );
  }
  const steps = stripSteps(flow.data, checkpoint, checkpoints);
  // the band stays one row: the done steps before the latest go first in a narrower window (flow.css)
  const lastDone = steps.map((s) => s.state).lastIndexOf("done");
  const data = flow.data;
  return (
    <span className="flow-strip" role="group" aria-label="Papers at each step">
      <span className="flow-long">
        {library}
        {steps.map((step, i) => (
          <span key={step.key} className={`flow-item${step.state === "done" && i < lastDone ? " older" : ""}${step.state === "done" ? " behind" : ""}`}>
            <span className="flow-sep" aria-hidden="true">
              ›
            </span>
            <span className={`flow-step ${step.state}`} aria-current={step.state === "here" ? "step" : undefined}>
              {emphasised(step.text)}
            </span>
          </span>
        ))}
      </span>
      {/* on a phone the one line is the way into the panel */}
      <button type="button" className="link flow-short" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        {emphasised(shortLine(steps, papers))}
      </button>
      <button type="button" className="link flow-open" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        Paper flow
      </button>
      {/* through a portal: the band's own styles must not reach the dialog's buttons */}
      {open && createPortal(<FlowPanel slug={slug} flow={data} onClose={() => setOpen(false)} />, document.body)}
    </span>
  );
}
