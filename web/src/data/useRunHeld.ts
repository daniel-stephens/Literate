// Whether the open review's agent runs are held for want of a model connection (#995): the server
// runs no model of its own and the review names none. Called once by StageView, and once by
// RunHeldFor for the chat beside it.
import { useEffect, useState } from "react";
import { OWN_MODEL_NEEDED, OWNER_MUST_CHOOSE, type Role } from "../access";
import { useReviewConfig } from "../reviewConfig";
import { loadServerConfig } from "./serverConfig";

/** Whether the server runs models of its own: null while loading, after a failure, or when an
 * older server does not say. */
export function useServerModels(): boolean | null {
  return useServerModelsAnswer().serverModels;
}

/** The same, with whether the server has answered yet (`settled`): a failure or an older server
 * settles with null, which is not the same as still waiting. */
export function useServerModelsAnswer(): { settled: boolean; serverModels: boolean | null } {
  const [answer, setAnswer] = useState<{ settled: boolean; serverModels: boolean | null }>({ settled: false, serverModels: null });
  useEffect(() => {
    let current = true;
    const adopt = (value: boolean | null) => {
      if (current) setAnswer({ settled: true, serverModels: value });
    };
    try {
      loadServerConfig().then(
        (config) =>
          adopt(
            typeof config?.server_models === "boolean"
              ? config.server_models
              : null,
          ),
        () => adopt(null),
      );
    } catch {
      adopt(null); // no config to read: hold nothing, the server's 409 covers it
    }
    return () => {
      current = false;
    };
  }, []);
  return answer;
}

/**
 * Why a run cannot start in review ``slug``, in words for the caller's ``role``; null when it can,
 * or when that is not known yet. A guess never holds: until both configs are read, the server's
 * 409 is the guard. Choosing a connection clears it at once (the save announces the new config).
 * A read-only member gets null: their role holds every write already.
 */
export function useRunHeld(
  slug: string,
  role: Role | undefined,
): string | null {
  const serverModels = useServerModels();
  const { config } = useReviewConfig(slug);
  if (
    serverModels !== false ||
    config === null ||
    role === undefined ||
    role === "read-only"
  )
    return null;
  if (config.connection != null) return null;
  return role === "owner" ? OWN_MODEL_NEEDED : OWNER_MUST_CHOOSE;
}
