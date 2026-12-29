// What the caller's role in the open project lets them do (H12-2b). The server refuses a
// read-only member's writes anyway (403); this only keeps the UI from offering them.
import { createContext, useContext } from "react";

/** The roles a project member can have (SPEC §3.10). */
export type Role = "owner" | "reviewer" | "read-only";

/** Whether the caller may change the open project: false for a read-only member. */
export const CanWrite = createContext(true);

/** Whether the person may act: their name is entered and their role may write. */
export function useCanAct(person: string): boolean {
  return useContext(CanWrite) && person.trim() !== "";
}

/** Said beside a control that is off because the person's role is read-only. A logged-in person
 * always has a name (H12-3), so a control that is off "for want of a name" is off for this. */
export const READ_ONLY = "Your role in this review is read-only.";

/** The same, naming what the role does not allow: "…read-only, so you cannot upload." */
export function cannot(what: string): string {
  return `Your role in this review is read-only, so you cannot ${what}.`;
}

/** Why the writes of Scoping and of Gather's upload wait: what the agent's running job is doing (#953). Null when they
 * need not; the server refuses them until the job ends. */
export const Held = createContext<string | null>(null);

/** Why an agent run cannot start, and only a run (#995): a server that runs no model of its own
 * (`LITERATE_SERVER_MODELS=off`) and a review with no model connection. Null when a run can start;
 * the server answers 409 anyway. Every other write stays open. */
export const RunHeld = createContext<string | null>(null);

/** Why a control that starts an agent run is off: the running job first (`Held`), then a missing
 * model connection (`RunHeld`); null when it may start. One reason, never both. */
export function useRunWait(): string | null {
  const held = useContext(Held);
  const runHeld = useContext(RunHeld);
  return held ?? runHeld;
}

/** Said to an owner, who can choose the review's model connection. */
export const OWN_MODEL_NEEDED =
  "Add your own model under Model connections and choose it for this review to run the agent.";

/** Said to a reviewer, who cannot choose it. */
export const OWNER_MUST_CHOOSE =
  "An owner of this review needs to choose a model connection before the agent can run.";

/** Told a write that failed: after a 409 the review is not as the page has it, so its status is
 * read again (#953). For the parts of a page that show their own errors. */
export const Refused = createContext<(err: unknown) => void>(() => {});
