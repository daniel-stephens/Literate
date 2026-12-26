// The Reason box on the Filter page lists the ticked criteria (#301): ticking one adds a line
// "ID: text.", unticking takes that line out again. Whatever the person typed stays, and a criterion
// line they edited is theirs, so it is not removed. The server stores the reason with its
// whitespace collapsed (`core.decisions.human_decision`), so the lines end in a full stop to read as
// sentences once joined: "Written in German. E1: Not in English."

/** The server's limit on a reason, after it collapses whitespace (`core.decisions.MAX_REASON`). */
export const MAX_REASON = 1000;

/** The reason's length as the server counts it: runs of whitespace are one space. */
export function reasonLength(reason: string): number {
  return squeeze(reason).length;
}

/** The line a ticked criterion adds to the reason: one line, ending as a sentence. */
export function criterionLine(id: string, text: string | null): string {
  const said = text ? squeeze(text) : "";
  if (said === "") return id;
  return `${id}: ${said}${/[.!?]$/.test(said) ? "" : "."}`;
}

function squeeze(text: string): string {
  return text.split(/\s+/).filter(Boolean).join(" ");
}

/**
 * `reason` after the ticked criteria changed from `before` to `after`: lines of criteria no longer
 * ticked are removed (only if unchanged), lines of newly ticked ones are added at the end.
 */
export function withCriteria(
  reason: string,
  before: readonly string[],
  after: readonly string[],
  text: (id: string) => string | null,
): string {
  const dropped = new Set(before.filter((id) => !after.includes(id)).map((id) => criterionLine(id, text(id))));
  const lines = reason === "" ? [] : reason.split("\n").filter((line) => !dropped.has(line));
  for (const id of after) {
    const line = criterionLine(id, text(id));
    if (!before.includes(id) && !lines.includes(line)) lines.push(line);
  }
  return lines.join("\n");
}
