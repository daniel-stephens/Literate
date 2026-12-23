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
