// What the chat shows while an agent works on a reply (#1067): a turning ring, a line that
// changes as the wait goes on, and the steps the agent has taken so far. The steps are the
// `tool.call` events it records as each tool finishes, so they are what it actually did.
import { useEffect, useState } from "react";

const STEP_LABEL: Record<string, string> = {
  read_protocol: "Read the protocol",
  read_brief: "Read the brief",
  list_papers: "Looked through the papers",
  search_paper_text: "Searched the papers' text",
  read_paper_pages: "Read pages of a paper",
};

/** A tool's name as a step a person can read: ``read_protocol`` → "Read the protocol". */
export function stepLabel(tool: string): string {
  if (STEP_LABEL[tool]) return STEP_LABEL[tool];
  const words = tool.replace(/_/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "A step";
}

/** The line under the ring after ``seconds`` of waiting, when no label is given. */
export function waitingLine(seconds: number, steps: number): string {
  if (seconds < 3 && steps === 0) return "Reading your message…";
  if (seconds < 20) return steps > 0 ? "Working on it…" : "Thinking…";
  if (seconds < 60) return "Writing the reply…";
  return "Still working: a long answer can take a minute or two…";
}

/** The bubble shown while a reply or a run is under way. ``label`` names a run (drafting,
 * revising); without one the line follows the wait. */
export default function Working({ label, steps }: { label?: string; steps: readonly string[] }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const started = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <li className="message agent typing">
      <span className="who">Literate</span>
      <p data-testid="running" role="status">
        <span className="chat-spinner" aria-hidden="true" />
        {label ?? waitingLine(seconds, steps.length)}
      </p>
      {steps.length > 0 && (
        <ul className="chat-steps" aria-label="What the agent has done so far">
          {steps.map((step, i) => (
            <li key={i}>
              <span aria-hidden="true">✓</span> {step}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
