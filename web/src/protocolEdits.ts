// The protocol as the form edits it (H1-12b): the structured protocol the API sends with the
// scoping view (`Draft.protocol`), changed by small pure functions, saved as JSON text. YAML is a
// superset of JSON, so the server reads it as it reads a YAML file.
//
// Ids are never renumbered: an existing item keeps its id and a new one takes the next free id.
// Records (screening decisions, answers) follow a criterion's or question's id across versions
// (H1-11a), so renumbering after a removal would void work on items the person did not change.

export type AnswerType = "text" | "yes_no" | "number" | "category";
export type QuestionKind = "extract" | "gap";

export interface ItemData {
  id: string;
  text: string;
}

export interface QuestionData extends ItemData {
  answer_type: AnswerType;
  categories: string[];
  kind: QuestionKind;
  serves: string[];
  source?: string;
  duplicate_of?: string | null;
}

export interface ProtocolData {
  review_question: string;
  research_questions: ItemData[];
  questions: QuestionData[];
  inclusion: ItemData[];
  exclusion: ItemData[];
  /** Fields the form does not edit (recommendation, clarifying questions, suggestions) are kept. */
  [other: string]: unknown;
}

export type ListName = "research_questions" | "questions" | "inclusion" | "exclusion";

export const ANSWER_TYPES: { value: AnswerType; label: string }[] = [
  { value: "text", label: "Free text" },
  { value: "yes_no", label: "Yes / no" },
  { value: "number", label: "Number" },
  { value: "category", label: "Category" },
];

const PREFIX: Record<ListName, string> = {
  research_questions: "RQ",
  questions: "Q",
  inclusion: "I",
  exclusion: "E",
};

/** A blank protocol for a person writing their own: one empty extract question to fill in. */
export function emptyProtocol(): ProtocolData {
  return {
    review_question: "",
    research_questions: [],
    questions: [newQuestion([])],
    inclusion: [],
    exclusion: [],
  };
}

/** A protocol from the API's `protocol` fact, or null when there is none to edit. */
export function fromDraft(value: unknown): ProtocolData | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const data = value as Record<string, unknown>;
  if (typeof data.review_question !== "string" || !Array.isArray(data.questions)) return null;
  const list = (key: string) => (Array.isArray(data[key]) ? (data[key] as unknown[]) : []);
  return {
    ...data,
    review_question: data.review_question,
    research_questions: list("research_questions").map(toItem),
    questions: list("questions").map(toQuestion),
    inclusion: list("inclusion").map(toItem),
    exclusion: list("exclusion").map(toItem),
  };
}

function toItem(value: unknown): ItemData {
  const item = (value ?? {}) as Record<string, unknown>;
  return { id: String(item.id ?? ""), text: String(item.text ?? "") };
}

function toQuestion(value: unknown): QuestionData {
  const q = (value ?? {}) as Record<string, unknown>;
  const strings = (v: unknown) => (Array.isArray(v) ? v.map(String) : []);
  return {
    ...q,
    ...toItem(q),
    answer_type: (q.answer_type as AnswerType) ?? "text",
    categories: strings(q.categories),
    kind: (q.kind as QuestionKind) ?? "extract",
    serves: strings(q.serves),
  };
}

/** The next free id for a list: one more than the highest number used (`Q3` after `Q1, Q2`).
 * `taken` adds ids that are no longer in the list but must not come back: those of the version
 * being edited, so a removed `Q4` is not reused for a different question. */
export function nextId(list: ListName, items: ItemData[], taken: readonly string[] = []): string {
  const prefix = PREFIX[list];
  const pattern = new RegExp(`^${prefix}(\\d+)$`);
  const used = [...items.map((item) => item.id), ...taken].map((id) => Number(pattern.exec(id)?.[1] ?? 0));
  return `${prefix}${Math.max(0, ...used) + 1}`;
}

function newQuestion(items: ItemData[], taken: readonly string[] = []): QuestionData {
  return {
    id: nextId("questions", items, taken),
    text: "",
    answer_type: "text",
    categories: [],
    kind: "extract",
    serves: [],
    source: "user",
  };
}

/** Every id in a protocol: pass the version being edited as `taken` to {@link addItem}. */
export function allIds(p: ProtocolData): string[] {
  return [...p.research_questions, ...p.questions, ...p.inclusion, ...p.exclusion].map((item) => item.id);
}

/** Add an empty item at the end of a list, with the next free id (never one in `taken`). */
export function addItem(p: ProtocolData, list: ListName, taken: readonly string[] = []): ProtocolData {
  const items = p[list];
  const added =
    list === "questions" ? newQuestion(items, taken) : { id: nextId(list, items, taken), text: "" };
  return { ...p, [list]: [...items, added] };
}

/** Remove an item. A removed research question leaves every `serves`; a removed question every
 * `duplicate_of`. */
export function removeItem(p: ProtocolData, list: ListName, id: string): ProtocolData {
  const next: ProtocolData = { ...p, [list]: p[list].filter((item) => item.id !== id) };
  if (list === "research_questions") {
    next.questions = next.questions.map((q) => ({ ...q, serves: q.serves.filter((rq) => rq !== id) }));
  }
  if (list === "questions") {
    next.questions = next.questions.map((q) => (q.duplicate_of === id ? { ...q, duplicate_of: null } : q));
  }
  return next;
}

/** Move an item one place up (-1) or down (+1); ids do not change. */
export function moveItem(p: ProtocolData, list: ListName, id: string, by: -1 | 1): ProtocolData {
  const items = [...p[list]];
  const at = items.findIndex((item) => item.id === id);
  const to = at + by;
  if (at < 0 || to < 0 || to >= items.length) return p;
  [items[at], items[to]] = [items[to], items[at]];
  return { ...p, [list]: items };
}

/** Change an item's text. */
export function setText(p: ProtocolData, list: ListName, id: string, text: string): ProtocolData {
  return { ...p, [list]: p[list].map((item) => (item.id === id ? { ...item, text } : item)) };
}

/** Change a question's other fields. A gap question is answered as text across the papers, and
 * only a category question keeps categories. */
export function setQuestion(
  p: ProtocolData,
  id: string,
  change: Partial<Omit<QuestionData, "id" | "text">>,
): ProtocolData {
  return {
    ...p,
    questions: p.questions.map((q) => {
      if (q.id !== id) return q;
      const next = { ...q, ...change };
      if (next.kind === "gap") next.answer_type = "text";
      if (next.answer_type !== "category") next.categories = [];
      return next;
    }),
  };
}

/** Categories as the person types them: one per line. */
export function parseCategories(text: string): string[] {
  return text.split("\n").map((line) => line.trim()).filter((line) => line !== "");
}

/** What stops the protocol being saved, in words; empty when it can be saved. The server checks
 * again (and a few rules more, such as length limits). */
export function problems(p: ProtocolData): string[] {
  const out: string[] = [];
  if (p.review_question.trim() === "") out.push("Write the review question.");
  if (p.questions.length === 0) out.push("Add at least one question.");
  else if (!p.questions.some((q) => q.kind === "extract")) {
    out.push("At least one question must be answered from each paper.");
  }
  for (const list of ["research_questions", "questions", "inclusion", "exclusion"] as ListName[]) {
    const seen = new Set<string>();
    for (const item of p[list]) {
      if (item.text.trim() === "") out.push(`${item.id || "An item"} is empty.`);
      if (seen.has(item.id)) out.push(`${item.id || "An item without an id"} is used twice.`); // hand-edited text
      seen.add(item.id);
    }
  }
  for (const q of p.questions) {
    if (q.answer_type === "category" && new Set(q.categories).size < 2) {
      out.push(`${q.id} needs at least two different categories.`);
    } else if (q.answer_type === "category" && new Set(q.categories).size !== q.categories.length) {
      out.push(`${q.id} lists a category twice.`);
    }
  }
  return out;
}

/** The text saved to the server: the protocol as JSON, read there as YAML. */
export function toText(p: ProtocolData): string {
  return `${JSON.stringify(p, null, 2)}\n`;
}
