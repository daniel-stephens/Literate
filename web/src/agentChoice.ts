// The agent a project's drafts and chat use from this page, kept in this browser per project.
// The server has no project-level setting for it yet: the CLI takes --runtime and --model.
import { useEffect, useState } from "react";
import type { AgentChoice } from "./api";

const EVENT = "literate:agent-choice";
const key = (slug: string) => `literate.agent.${slug}`;

export const SERVER_DEFAULT: AgentChoice = { runtime: "", model: "" };

export function loadChoice(slug: string): AgentChoice {
  try {
    const saved = JSON.parse(localStorage.getItem(key(slug)) ?? "null") as Partial<AgentChoice> | null;
    return {
      runtime: typeof saved?.runtime === "string" ? saved.runtime : "",
      model: typeof saved?.model === "string" ? saved.model : "",
    };
  } catch {
    return SERVER_DEFAULT; // unreadable: fall back rather than fail every send
  }
}

export function saveChoice(slug: string, choice: AgentChoice) {
  if (!choice.runtime && !choice.model) localStorage.removeItem(key(slug));
  else localStorage.setItem(key(slug), JSON.stringify(choice));
  window.dispatchEvent(new CustomEvent(EVENT, { detail: slug }));
}

/** The project's choice, updated when the settings change it. */
export function useAgentChoice(slug: string): AgentChoice {
  const [choice, setChoice] = useState(() => loadChoice(slug));
  useEffect(() => {
    const reload = () => setChoice(loadChoice(slug));
    window.addEventListener(EVENT, reload);
    window.addEventListener("storage", reload); // another tab
    return () => {
      window.removeEventListener(EVENT, reload);
      window.removeEventListener("storage", reload);
    };
  }, [slug]);
  return choice;
}

export const RUNTIME_LABEL: Record<string, string> = {
  openai: "OpenAI API",
  anthropic: "Anthropic API",
  claude_agent_sdk: "Claude Agent SDK",
  codex: "Codex CLI",
  fake: "Fake (tests)",
};
