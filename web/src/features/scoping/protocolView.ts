// A readable view of a protocol YAML file. The store writes PyYAML's block style
// (including plain scalars wrapped at 100 characters). Anything this cannot read is left
// as the YAML source in the stage view.

export interface CriterionView {
  id: string;
  text: string;
}

export interface QuestionView extends CriterionView {
  answerType: string;
  categories: string[];
  /** "extract": answered from each paper; "gap": answered across the papers in synthesis. */
  kind: string;
  /** The research questions (RQ…) this question helps answer. */
  serves: string[];
  source: string;
  duplicateOf: string | null;
}

export interface SuggestionView {
  id: string;
  kind: string;
  text: string;
  answerType: string;
  categories: string[];
}

export interface ProtocolView {
  reviewQuestion: string;
  researchQuestions: CriterionView[];
  questions: QuestionView[];
  inclusion: CriterionView[];
  exclusion: CriterionView[];
  recommendation: { reviewType: string; reason: string } | null;
  clarifying: string[];
  suggestions: SuggestionView[];
}

type Node = string | null | Node[] | { [key: string]: Node };

/** Parse a protocol file for display. Returns null when the text is not a protocol. */
export function readProtocol(text: string): ProtocolView | null {
  let data: Node;
  try {
    data = parseYaml(text);
  } catch {
    return null;
  }
  if (!isMap(data)) return null;
  const reviewQuestion = asString(data.review_question);
  if (reviewQuestion === null) return null;
  const questions = asList(data.questions).flatMap((item) => {
    const question = asQuestion(item);
    return question ? [question] : [];
  });
  return {
    reviewQuestion,
    researchQuestions: asCriteria(data.research_questions),
    questions,
    inclusion: asCriteria(data.inclusion),
    exclusion: asCriteria(data.exclusion),
    recommendation: asRecommendation(data.recommendation),
    clarifying: asList(data.clarifying_questions).flatMap((item) => {
      const value = asString(item);
      return value ? [value] : [];
    }),
    suggestions: asList(data.suggestions).flatMap((item) => {
      const question = asQuestion(item);
      if (!question || !isMap(item)) return [];
      const kind = asString(item.kind) ?? "question";
      return [{ id: question.id, kind, text: question.text, answerType: question.answerType, categories: question.categories }];
    }),
  };
}

const ANSWER_LABELS: Record<string, string> = {
  text: "Free text",
  yes_no: "Yes / no",
  number: "Number",
  category: "Category",
};

/** A short label for a question's answer type. Unknown types are shown as written. */
export function answerLabel(answerType: string): string {
  return ANSWER_LABELS[answerType] ?? answerType;
}

function asQuestion(node: Node): QuestionView | null {
  if (!isMap(node)) return null;
  const text = asString(node.text);
  if (text === null) return null;
  const id = asString(node.id) ?? "";
  const categories = strings(node.categories);
  return {
    id,
    text,
    answerType: asString(node.answer_type) ?? "text",
    categories,
    kind: asString(node.kind) ?? "extract",
    serves: strings(node.serves),
    source: asString(node.source) ?? "",
    duplicateOf: asString(node.duplicate_of),
  };
}

function strings(node: Node | undefined): string[] {
  return asList(node).flatMap((item) => {
    const value = asString(item);
    return value ? [value] : [];
  });
}

function asCriteria(node: Node | undefined): CriterionView[] {
  return asList(node).flatMap((item) => {
    if (!isMap(item)) return [];
    const text = asString(item.text);
    if (text === null) return [];
    return [{ id: asString(item.id) ?? "", text }];
  });
}

function asRecommendation(node: Node | undefined): ProtocolView["recommendation"] {
  if (!isMap(node)) return null;
  const reviewType = asString(node.review_type);
  const reason = asString(node.reason);
  if (reviewType === null || reason === null) return null;
  return { reviewType, reason };
}

function asString(node: Node | undefined): string | null {
  return typeof node === "string" && node.trim() !== "" ? node : null;
}

function asList(node: Node | undefined): Node[] {
  return Array.isArray(node) ? node : [];
}

function isMap(node: Node | undefined): node is { [key: string]: Node } {
  return typeof node === "object" && node !== null && !Array.isArray(node);
}

function parseYaml(text: string): Node {
  const lines = text.split(/\r?\n/).map((line) => line.replace(/\s+$/, ""));
  let index = 0;

  function peek(): { indent: number; text: string } | null {
    while (index < lines.length && lines[index].trim() === "") index += 1;
    if (index >= lines.length) return null;
    const line = lines[index];
    const indent = line.match(/^ */)?.[0].length ?? 0;
    return { indent, text: line.slice(indent) };
  }

  function parseMap(indent: number): { [key: string]: Node } {
    const map: { [key: string]: Node } = {};
    while (true) {
      const line = peek();
      if (!line || line.indent < indent || line.text.startsWith("- ") || !line.text.includes(":")) break;
      index += 1;
      const [key, raw] = splitKey(line.text);
      map[key] = readValue(raw, line.indent);
    }
    return map;
  }

  function parseList(indent: number): Node[] {
    const items: Node[] = [];
    while (true) {
      const line = peek();
      if (!line || line.indent !== indent || !line.text.startsWith("- ")) break;
      index += 1;
      const rest = line.text.slice(2);
      if (rest.startsWith("{") && rest.endsWith("}")) items.push(parseFlowMap(rest));
      else if (rest.includes(":")) items.push(parseItemMap(rest, indent));
      else items.push(readPlain(rest, indent));
    }
    return items;
  }

  function parseItemMap(first: string, dashIndent: number): { [key: string]: Node } {
    const map: { [key: string]: Node } = {};
    const [key, raw] = splitKey(first);
    map[key] = readValue(raw, dashIndent + 2);
    while (true) {
      const line = peek();
      if (!line || line.indent <= dashIndent || line.text.startsWith("- ") || !line.text.includes(":")) break;
      index += 1;
      const [nextKey, nextRaw] = splitKey(line.text);
      map[nextKey] = readValue(nextRaw, line.indent);
    }
    return map;
  }

  function readValue(raw: string, keyIndent: number): Node {
    if (raw === "" ) {
      const next = peek();
      if (next?.text.startsWith("- ")) return parseList(next.indent);
      if (next && next.indent > keyIndent) return parseMap(next.indent);
      return "";
    }
    if (raw === "[]") return [];
    if (raw === "null" || raw === "~") return null;
    return readPlain(raw, keyIndent);
  }

  function readPlain(raw: string, keyIndent: number): string | null {
    if (raw === "null" || raw === "~") return null;
    if (raw.startsWith("'") || raw.startsWith('"')) return unquote(raw);
    const parts = [raw];
    while (true) {
      const next = peek();
      if (!next || next.indent <= keyIndent || next.text.startsWith("- ")) break;
      index += 1;
      parts.push(next.text.trim());
    }
    return parts.join(" ");
  }

  const root = parseMap(0);
  return root;
}

function splitKey(text: string): [string, string] {
  const at = text.indexOf(":");
  const key = text.slice(0, at).trim();
  const raw = text.slice(at + 1).trim();
  return [key, raw];
}

function parseFlowMap(text: string): { [key: string]: Node } {
  const body = text.trim().slice(1, -1);
  const map: { [key: string]: Node } = {};
  if (body.trim() === "") return map;
  for (const part of body.split(",")) {
    const [key, raw] = splitKey(part.trim());
    map[key] = raw === "null" ? null : unquote(raw);
  }
  return map;
}

function unquote(raw: string): string {
  if (raw.startsWith("'") && raw.endsWith("'")) return raw.slice(1, -1).replaceAll("''", "'");
  if (raw.startsWith('"') && raw.endsWith('"')) {
    return raw.slice(1, -1).replace(/\\n/g, "\n").replace(/\\"/g, '"').replace(/\\\\/g, "\\");
  }
  return raw;
}
