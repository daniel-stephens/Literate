// Words for where a review is: the stage bar, the project cards and the next-step note all read
// from here, so the same state is described the same way everywhere.
import type { ProjectStatus, Status } from "./api";

export const STAGES = [
  { id: "project", label: "Project", title: "Project settings" },
  { id: "scoping", label: "Scoping", title: "Scoping" },
  { id: "gather", label: "Gather", title: "Gather papers" },
  { id: "filter", label: "Filter", title: "Filter papers" },
  { id: "review", label: "Review", title: "Review papers" },
  { id: "appraisal", label: "Appraisal", title: "Appraise the studies" },
  { id: "synthesis", label: "Synthesis", title: "Synthesis" },
] as const;

/** The two screening phases of a systematic review; a scoping review has only `filter`. */
export const FILTER_STEPS: Record<string, string> = {
  filter: "Title & abstract",
  "filter.fulltext": "Full text",
};

/** Stages a review type does not use unless its checkpoints say so (older servers send none). */
const OPTIONAL_STAGES = new Set(["appraisal"]);

/**
 * The stages a project's review type uses, in order: every stage with a checkpoint in
 * `checkpoints` (the status API's list). Without a list, the scoping stages.
 */
export function stagesFor(checkpoints?: readonly string[]) {
  const used = checkpoints ? new Set(checkpoints.map(stageOf)) : null;
  return STAGES.filter((s) => (used ? used.has(s.id) : !OPTIONAL_STAGES.has(s.id)));
}

/** The sub-step a checkpoint is at, for the stage bar: a Gather step, or a screening phase when
 * the review has two; `undefined` for a stage without sub-steps. */
export function stepLabel(checkpoint: string, checkpoints?: readonly string[]): string | undefined {
  if (GATHER_STEPS[checkpoint]) return GATHER_STEPS[checkpoint];
  return checkpoints?.includes("filter.fulltext") ? FILTER_STEPS[checkpoint] : undefined;
}

/** Position of a checkpoint in `stages`; past the end for "done". */
export function positionIn(stages: readonly { id: string }[], checkpoint: string): number {
  if (checkpoint === "done") return stages.length;
  return stages.findIndex((s) => s.id === stageOf(checkpoint));
}

export const GATHER_STEPS: Record<string, string> = {
  "gather.upload": "Upload",
  "gather.search": "Search",
  "gather.snowball": "Snowball",
};

/** The stage a checkpoint belongs to: "gather.search" is in "gather". */
export function stageOf(checkpoint: string): string {
  return checkpoint.split(".")[0];
}

export function stageLabel(stage: string): string {
  return STAGES.find((s) => s.id === stage)?.label ?? stage;
}

export function stageTitle(stage: string): string {
  if (stage === "done") return "Review complete";
  return STAGES.find((s) => s.id === stage)?.title ?? stage;
}

/** Position in the stage bar; "done" is past the last stage. */
export function stageIndex(checkpoint: string): number {
  if (checkpoint === "done") return STAGES.length;
  return STAGES.findIndex((s) => s.id === stageOf(checkpoint));
}

export const STATUS_WORDS: Record<Status, string> = {
  not_started: "Not started",
  drafting: "Agent drafting",
  awaiting_review: "Waiting for you",
  approved: "Approved",
  sent_back: "Sent back",
  failed: "Failed",
};

/** What a person most needs to know about a review, in one line, for the projects page. */
export function summary(status: ProjectStatus): string {
  if (status.done || status.checkpoint === "done") return "Review complete";
  const stage = stageOf(status.checkpoint);
  const where = GATHER_STEPS[status.checkpoint] ? `Gather · ${GATHER_STEPS[status.checkpoint]}` : stageLabel(stage);
  if (stage === "project" && status.status === "awaiting_review") return "Waiting for you to approve the settings";
  if (stage === "scoping") {
    if (status.status === "awaiting_review") return "Waiting for you to approve the protocol";
    if (status.status === "drafting") return "The agent is drafting the protocol";
    if (status.status === "not_started") return "Next: describe the review in the chat";
    if (status.status === "sent_back") return "Sent back: the agent will draft again";
  }
  if (status.status === "awaiting_review") return `${where}: waiting for you`;
  return `${where}: ${STATUS_WORDS[status.status].toLowerCase()}`;
}

export interface NextStep {
  title: string;
  body: string;
  tone: "you" | "agent" | "info" | "problem";
}

/** What the person should do now, for the stage the project is at. */
export function nextStep(status: ProjectStatus): NextStep {
  const { checkpoint } = status;
  const stage = stageOf(checkpoint);
  if (status.done || checkpoint === "done") {
    return {
      title: "The review is complete",
      body: "The report is signed off. Download it and the exports below: the PRISMA counts, the references, the tables and the appendices.",
      tone: "info",
    };
  }
  if (stage === "project") {
    return status.status === "awaiting_review"
      ? {
          title: "Check the setup, then start",
          body: "Pick the LLM, the databases and the budget below. Start scoping when they look right: you and the agent then write the protocol together.",
          tone: "you",
        }
      : { title: "Project settings", body: "The setup and the rules this review follows.", tone: "info" };
  }
  if (stage === "scoping") {
    switch (status.status) {
      case "awaiting_review":
        return {
          // drawn as one line over scoping's three steps (StageView's CheckTheDraft), not as a box
          title: "Check the draft",
          body: "Read the draft, try its criteria on your papers, then approve it or send it back.",
          tone: "you",
        };
      case "drafting":
        return {
          title: "The agent is drafting the protocol",
          body: "This usually takes under a minute. It shows up here as soon as it's ready.",
          tone: "agent",
        };
      case "sent_back":
        return {
          title: "Sent back to the agent",
          body: "Add anything else in the chat, then press Draft the protocol. The agent drafts again with your note.",
          tone: "info",
        };
      case "failed":
        return {
          title: "The last draft failed",
          body: "Press Draft the protocol in the chat to try again. The reason is in the chat and below.",
          tone: "problem",
        };
      default:
        return {
          title: "Talk your review through in the chat",
          body: "Say what it should cover and why. The agent asks what it needs, one or two questions at a time, and keeps what it understood below. When it looks right, press Draft the protocol. Not sure yet? Press Explore for a few directions to choose from; they show up under Directions.",
          tone: "you",
        };
    }
  }
  if (stage === "gather") return gatherStep(status);
  if (stage === "filter") return filterStep(status);
  if (stage === "review") return reviewStep(status);
  if (stage === "appraisal") return appraisalStep(status);
  if (stage === "synthesis") return synthesisStep(status);
  return {
    title: "Waiting for your decision",
    body: "Check the draft below, then approve it or send it back with a note.",
    tone: "you",
  };
}

/** What to do at appraisal; the Appraisal page has the grid, the judgements and the run. */
function appraisalStep(status: ProjectStatus): NextStep {
  switch (status.status) {
    case "awaiting_review":
      return {
        title: "Check the judgements, then decide",
        body: "Open the judgements that need you, failed quotes and \"not reported\" first: each shows its quote in the paper. Confirm or override every one, then approve the appraisal.",
        tone: "you",
      };
    case "drafting":
      return {
        title: "Appraisal in progress",
        body: "The agent appraises each included study, criterion by criterion. This page updates as it goes.",
        tone: "agent",
      };
    case "failed":
      return {
        title: "The last appraisal run stopped",
        body: "The reason is below. Studies appraised so far are kept; resume to appraise the rest.",
        tone: "problem",
      };
    default:
      return {
        title: "Appraise each included study",
        body: "The agent sets each study's design with a reason, then judges every criterion of the quality checklist, quoting the paper where it can. You confirm or override every judgement.",
        tone: "you",
      };
  }
}

/** What to do at synthesis; the Synthesis page has the run, the report and the exports. */
function synthesisStep(status: ProjectStatus): NextStep {
  switch (status.status) {
    case "drafting":
      return {
        title: "The agent is writing the report",
        body: "It reads every included paper's answers, with their quotes, and writes the themes, gaps and contradictions for each question. This page updates when the report is ready.",
        tone: "agent",
      };
    case "awaiting_review":
      return {
        title: "Read the report, then decide",
        body: "Approving signs off the report and writes the exports. Not right yet? Send it back with a note and the agent writes it again.",
        tone: "you",
      };
    case "sent_back":
      return {
        title: "Sent back with your notes",
        body: "Run the agent again: it reads your notes and the report you sent back.",
        tone: "you",
      };
    case "failed":
      return {
        title: "The last run stopped",
        body: "The reason is below. Run the agent again; it starts from the protocol and the answers as they are now.",
        tone: "problem",
      };
    default:
      return {
        title: "Write the report",
        body: "The agent reads every included paper's answers, with their quotes, and writes the themes, gaps and contradictions for each question, citing the papers. You then read it and sign it off.",
        tone: "you",
      };
  }
}

const LATER: Record<string, string> = {
  project: "The review's rules: who reviews, what a person must check, and the reporting checklist.",
  scoping: "You and the agent write the protocol: the review question, the questions to answer from each paper, and what to include or exclude.",
  gather: "Papers come in three ways: your own PDFs, database searches built from the protocol, and the references of papers you include.",
  filter: "Each paper is included or excluded against the criteria you approved, with the criterion and the reason. The agent is checked against your own labels first.",
  review: "Each included paper is answered question by question, with a quote and a page number that are checked against the paper.",
  appraisal: "Each included study's quality is judged criterion by criterion with a published checklist; you confirm or override every judgement.",
  synthesis: "The report: themes, gaps and contradictions for each question, with citations, PRISMA counts and exports.",
};

const DONE_TITLE: Record<string, string> = { project: "Settings approved", scoping: "Protocol approved" };

const GATHER_UPLOAD_ONLY = "Papers come in by upload: the PDFs you add. Searching the databases is switched off.";

/** A stage the person is looking at that is not the current one; ``search`` is the server's switch. */
export function aboutStage(stage: string, checkpoint: string, search = true): { title: string; body: string } {
  const here = stageIndex(checkpoint);
  const there = STAGES.findIndex((s) => s.id === stage);
  const body = stage === "gather" && !search ? GATHER_UPLOAD_ONLY : (LATER[stage] ?? "");
  if (there < here) return { title: DONE_TITLE[stage] ?? `${stageLabel(stage)} is done`, body };
  return { title: `${stageLabel(stage)} comes later`, body };
}

/** What to do at filter; the Filter page has the queue, the decisions and the run. */
function filterStep(status: ProjectStatus): NextStep {
  if (status.checkpoint === "filter.fulltext") return fulltextStep(status);
  switch (status.status) {
    case "awaiting_review":
      return {
        title: "Check the screening, then decide",
        body: "Go through the papers that need you, then approve the screening. Excluded papers leave the review; included ones go on to the questions.",
        tone: "you",
      };
    case "drafting":
      return {
        title: "Screening in progress",
        body: "Label the calibration papers if any are left, then run or resume the filter agent below.",
        tone: "agent",
      };
    case "failed":
      return {
        title: "The last screening run stopped",
        body: "The reason is below. Decisions made so far are kept; resume to screen the rest.",
        tone: "problem",
      };
    default:
      return {
        title: "Screen the papers against your criteria",
        body: "First label a few calibration papers yourself, without seeing the agent's verdict. The agent is measured against you, then screens the rest, giving the criterion and the reason for each decision.",
        tone: "you",
      };
  }
}

/** What to do at full-text screening (H8-3); the Full text step of the Filter page has the controls. */
function fulltextStep(status: ProjectStatus): NextStep {
  switch (status.status) {
    case "awaiting_review":
      return {
        title: "Settle every report, then approve",
        body: "Confirm or change each full-text decision, and mark the reports you could not get as not retrieved. Each exclusion names one reason.",
        tone: "you",
      };
    case "drafting":
      return {
        title: "Full-text screening in progress",
        body: "The agent reads each report kept at title and abstract. A report with no PDF waits: upload it, or mark it not retrieved.",
        tone: "agent",
      };
    case "failed":
      return {
        title: "The last full-text run stopped",
        body: "The reason is below: often a report still waits for its PDF. Upload it, or mark the report not retrieved, then resume. Decisions made so far are kept.",
        tone: "problem",
      };
    default:
      return {
        title: "Read the kept papers in full",
        body: "Every paper included or left unsure at title and abstract is sought. The agent reads each one's full text and gives one reason for every exclusion; you confirm or change each decision.",
        tone: "you",
      };
  }
}

/** What to do at review; the Review page has the grid, the evidence and the run. */
function reviewStep(status: ProjectStatus): NextStep {
  switch (status.status) {
    case "awaiting_review":
      return {
        title: "Check the answers, then decide",
        body: "Open the answers that need you: each shows its quote in the paper. Verify or correct them, then approve the review.",
        tone: "you",
      };
    case "drafting":
      return {
        title: "Review in progress",
        body: "Check the calibration answers if any wait for you, then run or resume the review agent below.",
        tone: "agent",
      };
    case "failed":
      return {
        title: "The last review run stopped",
        body: "The reason is below. Answers made so far are kept; resume to answer the rest.",
        tone: "problem",
      };
    default:
      return {
        title: "Answer the questions for each included paper",
        body: "The agent answers every question with a quote and a page, and each quote is checked against the paper. It starts with a few calibration papers, which you check before it does the rest.",
        tone: "you",
      };
  }
}

/** Whether the server searches databases; a status from an older server, without the field, does. */
export function searchOn(status: ProjectStatus): boolean {
  return status.search !== false;
}

/** What to do at a gather step; the Gather page has the controls for each. */
function gatherStep(status: ProjectStatus): NextStep {
  const { checkpoint } = status;
  const awaiting = status.status === "awaiting_review";
  const drafting = status.status === "drafting";
  if (!searchOn(status)) {
    if (checkpoint === "gather.upload") {
      // an empty library has no Next to press (the page shows it only with papers)
      return awaiting && status.papers > 0
        ? {
            title: "Check the library, then go on",
            body: "Next: screen the papers, below, approves it with your name and moves on to screening. Drop more PDFs on the library to add papers.",
            tone: "you",
          }
        : {
            title: "Add your PDFs",
            body: "Upload the papers for this review below. Papers come in by upload only: searching the databases is switched off.",
            tone: "you",
          };
    }
    return {
      title: "Searching is switched off",
      body: "Papers come in by upload only. Go back to Upload on this page and approve the library again to move on to screening.",
      tone: "problem",
    };
  }
  if (checkpoint === "gather.upload") {
    return awaiting
      ? {
          title: "Check the library, then go on",
          body: "Next: search the databases, below, approves it with your name and the agent drafts a query for each database. Upload more in the Library panel to add papers.",
          tone: "you",
        }
      : {
          title: "Add your PDFs",
          body: "Upload the papers you already have below, or use the ones you added earlier. They are the seed papers the searches are checked against.",
          tone: "you",
        };
  }
  if (checkpoint === "gather.search") {
    if (awaiting) {
      return {
        title: "Check the searches, then decide",
        body: "First you approve the queries, then the results they bring back. Send back with a note to change them.",
        tone: "you",
      };
    }
    return {
      title: "Search the databases",
      body: "The agent writes a query for each database from the protocol and pilot-tests it. Start it below.",
      tone: drafting ? "agent" : status.status === "failed" ? "problem" : "you",
    };
  }
  return awaiting
    ? {
        title: "Check the selection, then decide",
        body: "Approving adds the proposed papers to the library and moves on to filtering.",
        tone: "you",
      }
    : {
        title: "Follow the citations",
        body: "Literate looks up the references and citing papers of the library, and the agent proposes the relevant ones.",
        tone: drafting ? "agent" : status.status === "failed" ? "problem" : "you",
      };
}

/** What the approve button names at each checkpoint. */
const APPROVE_WHAT: Record<string, string> = {
  project: "settings",
  scoping: "scoping",
  "gather.upload": "the library",
  "gather.search": "the search results",
  "gather.snowball": "the selection",
  filter: "the screening",
  "filter.fulltext": "the full-text screening",
  review: "the review",
  appraisal: "the appraisal",
  synthesis: "the report",
};

/** The approve button's words at `checkpoint` (`Approve the screening`, …). */
export function approveLabel(checkpoint: string): string {
  return `Approve ${APPROVE_WHAT[checkpoint] ?? checkpoint}`;
}

/** What the review has spent on agent calls: cents, or "under $0.01" for a little more than none. */
export function spentLabel(usd: number): string {
  if (usd > 0 && usd < 0.005) return "under $0.01 spent";
  return `$${usd.toFixed(2)} spent`;
}

/** How the facts band says where a review is: the stage, its step where it has one, and the
 * status, in words ("Gather: upload · waiting for your check"); "Complete" once it is done. The
 * checkpoint's id is for the pill's title, not its text (H14-4). */
export function placeLabel(checkpoint: string, status: Status): string {
  if (checkpoint === "done") return "Complete";
  const step = GATHER_STEPS[checkpoint] ?? (checkpoint === "filter.fulltext" ? FILTER_STEPS[checkpoint] : undefined);
  const place = step ? `${stageLabel(stageOf(checkpoint))}: ${step.toLowerCase()}` : stageLabel(stageOf(checkpoint));
  return `${place} · ${PLACE_STATUS[status]}`;
}

const PLACE_STATUS: Record<Status, string> = {
  not_started: "not started",
  drafting: "agent working",
  awaiting_review: "waiting for your check",
  approved: "approved",
  sent_back: "sent back",
  failed: "failed",
};
