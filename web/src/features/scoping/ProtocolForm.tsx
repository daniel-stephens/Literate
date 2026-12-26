// Write or edit the protocol with a form (H1-12b): the review question, research questions,
// questions (kind, answer type, categories, research questions served) and the inclusion and
// exclusion criteria. "Edit as text" switches to the protocol's text for anything the form does
// not cover. Used to write the protocol without the agent, to edit a draft and to amend it.
import { useState, type ReactNode } from "react";
import {
  ANSWER_TYPES,
  addItem,
  allIds,
  fromDraft,
  moveItem,
  parseCategories,
  problems,
  removeItem,
  setQuestion,
  setText,
  toText,
  type AnswerType,
  type ItemData,
  type ListName,
  type ProtocolData,
  type QuestionData,
} from "./protocolEdits";

interface Props {
  /** The protocol to start from (structured). */
  initial: ProtocolData;
  /** Its text as stored (YAML), shown when the person edits as text before changing the form. */
  initialText?: string;
  /** Heading of the form. */
  title: string;
  /** Text of the save button. */
  saveLabel: string;
  /** Saving is in progress or not allowed (no name, a stale base); the reason is shown elsewhere. */
  disabled: boolean;
  /** Extra fields under the form (the amendment's reason). */
  children?: ReactNode;
  /** Whether the save button also needs a change from `initial` (an edit or an amendment does). */
  needsChange?: boolean;
  /** Open on the text (the stored file could not be read into the form). */
  startAsText?: boolean;
  onSave: (text: string) => void;
  onCancel: () => void;
}

export default function ProtocolForm({
  initial,
  initialText,
  title,
  saveLabel,
  disabled,
  children,
  needsChange = false,
  startAsText = false,
  onSave,
  onCancel,
}: Props) {
  const [protocol, setProtocol] = useState<ProtocolData>(initial);
  /** The text being edited, or null while the form is shown. */
  const [text, setTextMode] = useState<string | null>(startAsText ? (initialText ?? "") : null);
  const [textError, setTextError] = useState<string | null>(null);
  const changed = toText(protocol) !== toText(initial);
  // ids of the version being edited: a removed item's id is never given to a new one
  const [taken] = useState(() => allIds(initial));
  const issues = problems(protocol);

  function showText() {
    setTextMode(!changed && initialText ? initialText : toText(protocol));
    setTextError(null);
  }

  function showForm() {
    if (text === null) return;
    // unchanged text goes back to the form as it was, unless the form never held this protocol
    // (opened as text because the stored file could not be read: `initial` is not that file)
    if (!startAsText && text === (!changed && initialText ? initialText : toText(protocol))) {
      setTextMode(null);
      return;
    }
    const parsed = readJson(text);
    if (parsed === null) {
      setTextError("The form opens text in the JSON form it saves. Save this text as it is, or cancel.");
      return;
    }
    setProtocol(parsed);
    setTextMode(null);
  }

  const update = (next: ProtocolData) => setProtocol(next);

  if (text !== null) {
    const textChanged = text !== (initialText ?? toText(initial));
    return (
      <section className="editor protocol-form">
        <div className="form-head">
          <h2>{title}</h2>
          <button type="button" className="link" onClick={showForm}>
            Edit with the form
          </button>
        </div>
        <p>Saving stores a new version. The previous one stays in the project.</p>
        <textarea aria-label="Protocol text" value={text} spellCheck={false} onChange={(e) => setTextMode(e.target.value)} />
        {textError && (
          <p className="error" role="alert">
            {textError}
          </p>
        )}
        {children}
        <div className="actions">
          <button type="button" disabled={disabled || (needsChange && !textChanged)} onClick={() => onSave(text)}>
            {saveLabel}
          </button>
          <button type="button" className="secondary" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="editor protocol-form">
      <div className="form-head">
        <h2>{title}</h2>
        <button type="button" className="link" onClick={showText}>
          Edit as text
        </button>
      </div>
      <p>Saving stores a new version. The previous one stays in the project.</p>

      <label className="field">
        <span>Review question</span>
        <textarea
          aria-label="Review question"
          rows={2}
          value={protocol.review_question}
          onChange={(e) => update({ ...protocol, review_question: e.target.value })}
        />
      </label>

      <ItemList
        list="research_questions"
        title="Research questions"
        hint="What the review as a whole answers. Questions below can say which ones they serve."
        addLabel="Add a research question"
        taken={taken}
        protocol={protocol}
        update={update}
      />

      <fieldset className="form-list">
        <legend>Questions</legend>
        <p className="hint">
          Answered from each paper, or across the papers (a gap question, answered in synthesis as text).
        </p>
        {protocol.questions.map((q, at) => (
          <QuestionRow
            key={q.id}
            question={q}
            first={at === 0}
            last={at === protocol.questions.length - 1}
            protocol={protocol}
            update={update}
          />
        ))}
        <button type="button" className="secondary" onClick={() => update(addItem(protocol, "questions", taken))}>
          Add a question
        </button>
      </fieldset>

      <ItemList
        list="inclusion"
        title="Inclusion criteria"
        hint="A paper must meet every one."
        addLabel="Add an inclusion criterion"
        taken={taken}
        protocol={protocol}
        update={update}
      />
      <ItemList
        list="exclusion"
        title="Exclusion criteria"
        hint="A paper meeting any one is left out."
        addLabel="Add an exclusion criterion"
        taken={taken}
        protocol={protocol}
        update={update}
      />

      {children}
      {issues.length > 0 && (
        <ul className="form-problems" aria-label="Before saving">
          {issues.map((issue, at) => (
            <li key={at}>{issue}</li>
          ))}
        </ul>
      )}
      <div className="actions">
        <button
          type="button"
          disabled={disabled || issues.length > 0 || (needsChange && !changed)}
          onClick={() => onSave(toText(protocol))}
        >
          {saveLabel}
        </button>
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </section>
  );
}

/** The text as a protocol, with what hand-written JSON leaves out filled in; null if it is not one. */
function readJson(text: string): ProtocolData | null {
  try {
    return fromDraft(JSON.parse(text));
  } catch {
    return null;
  }
}

interface ListProps {
  list: ListName;
  title: string;
  hint: string;
  addLabel: string;
  /** Ids a new item must not take (those of the version being edited). */
  taken: readonly string[];
  protocol: ProtocolData;
  update: (next: ProtocolData) => void;
}

function ItemList({ list, title, hint, addLabel, taken, protocol, update }: ListProps) {
  const items: ItemData[] = protocol[list];
  return (
    <fieldset className="form-list">
      <legend>{title}</legend>
      <p className="hint">{hint}</p>
      {items.map((item, at) => (
        <div className="form-item" key={item.id}>
          <span className="form-id">{item.id}</span>
          <input
            aria-label={`${item.id} text`}
            value={item.text}
            onChange={(e) => update(setText(protocol, list, item.id, e.target.value))}
          />
          <RowButtons
            id={item.id}
            first={at === 0}
            last={at === items.length - 1}
            onMove={(by) => update(moveItem(protocol, list, item.id, by))}
            onRemove={() => update(removeItem(protocol, list, item.id))}
          />
        </div>
      ))}
      <button type="button" className="secondary" onClick={() => update(addItem(protocol, list, taken))}>
        {addLabel}
      </button>
    </fieldset>
  );
}

interface QuestionProps {
  question: QuestionData;
  first: boolean;
  last: boolean;
  protocol: ProtocolData;
  update: (next: ProtocolData) => void;
}

function QuestionRow({ question: q, first, last, protocol, update }: QuestionProps) {
  // the categories box keeps what the person types (blank lines included) until they leave it
  const [categories, setCategories] = useState<string | null>(null);
  const change = (fields: Partial<QuestionData>) => update(setQuestion(protocol, q.id, fields));
  return (
    <div className="form-item question" data-testid={`question-${q.id}`}>
      <span className="form-id">{q.id}</span>
      <div className="form-question">
        <input aria-label={`${q.id} text`} value={q.text} onChange={(e) => update(setText(protocol, "questions", q.id, e.target.value))} />
        <div className="form-row">
          <label>
            <span>Answered</span>
            <select
              aria-label={`${q.id} kind`}
              value={q.kind}
              onChange={(e) => change({ kind: e.target.value as QuestionData["kind"] })}
            >
              <option value="extract">from each paper</option>
              <option value="gap">across the papers (gap)</option>
            </select>
          </label>
          <label>
            <span>Answer</span>
            <select
              aria-label={`${q.id} answer type`}
              value={q.answer_type}
              disabled={q.kind === "gap"}
              onChange={(e) => change({ answer_type: e.target.value as AnswerType })}
            >
              {ANSWER_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        {q.answer_type === "category" && (
          <label className="field">
            <span>Categories, one per line</span>
            <textarea
              aria-label={`${q.id} categories`}
              rows={3}
              value={categories ?? q.categories.join("\n")}
              onChange={(e) => {
                setCategories(e.target.value);
                change({ categories: parseCategories(e.target.value) });
              }}
              onBlur={() => setCategories(null)}
            />
          </label>
        )}
        {protocol.research_questions.length > 0 && (
          <div className="form-serves" role="group" aria-label={`${q.id} serves`}>
            <span>Serves</span>
            {protocol.research_questions.map((rq) => (
              <label key={rq.id} title={rq.text}>
                <input
                  type="checkbox"
                  aria-label={`${q.id} serves ${rq.id}`}
                  checked={q.serves.includes(rq.id)}
                  onChange={(e) =>
                    change({
                      serves: e.target.checked
                        ? protocol.research_questions.map((r) => r.id).filter((id) => id === rq.id || q.serves.includes(id))
                        : q.serves.filter((id) => id !== rq.id),
                    })
                  }
                />
                {rq.id}
              </label>
            ))}
          </div>
        )}
      </div>
      <RowButtons
        id={q.id}
        first={first}
        last={last}
        onMove={(by) => update(moveItem(protocol, "questions", q.id, by))}
        onRemove={() => update(removeItem(protocol, "questions", q.id))}
      />
    </div>
  );
}

function RowButtons({
  id,
  first,
  last,
  onMove,
  onRemove,
}: {
  id: string;
  first: boolean;
  last: boolean;
  onMove: (by: -1 | 1) => void;
  onRemove: () => void;
}) {
  return (
    <div className="form-buttons">
      <button type="button" className="link" aria-label={`Move ${id} up`} disabled={first} onClick={() => onMove(-1)}>
        ↑
      </button>
      <button type="button" className="link" aria-label={`Move ${id} down`} disabled={last} onClick={() => onMove(1)}>
        ↓
      </button>
      <button type="button" className="link" aria-label={`Remove ${id}`} onClick={onRemove}>
        Remove
      </button>
    </div>
  );
}
