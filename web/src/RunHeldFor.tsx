// The run hold (#995) for a part of the page outside StageView's shell: the chat beside it.
import type { ReactNode } from "react";
import { RunHeld, type Role } from "./access";
import { useRunHeld } from "./data/useRunHeld";

/** Gives ``children`` the review's run hold, as StageView gives the stages. */
export function RunHeldFor({
  slug,
  role,
  children,
}: {
  slug: string;
  role: Role | undefined;
  children: ReactNode;
}) {
  return (
    <RunHeld.Provider value={useRunHeld(slug, role)}>
      {children}
    </RunHeld.Provider>
  );
}
