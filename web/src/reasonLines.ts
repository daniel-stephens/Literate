// The Reason box on the Filter page lists the ticked criteria (#301): ticking one adds a line
// "ID: text", unticking takes that line out again. Whatever the person typed stays, and a criterion
// line they edited is theirs, so it is not removed.

/** The line a ticked criterion adds to the reason. */
export function criterionLine(id: string, text: string | null): string {
  return text ? `${id}: ${text}` : id;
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
