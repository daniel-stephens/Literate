// The job the server is running for a review (#953). While there is one the server refuses every
// write, also after the draft it writes is on screen: the page holds its buttons back and says why.
import type { RunningJob } from "./api";

/** What the agent is still doing, for beside the buttons that wait for it. */
export function runningNote(job: RunningJob): string {
  switch (job.name) {
    case "run scoping":
    case "revise scoping":
      return "The agent is still writing the draft.";
    case "explore scoping":
      return "The agent is still exploring directions.";
    case "try the criteria":
      return "The agent is still trying the criteria on your papers.";
    case "draft queries":
      return "The agent is still writing your queries.";
    default:
      return "The agent is still working on this review.";
  }
}
