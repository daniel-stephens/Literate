import { answerLabel, readProtocol, type ProtocolView, type QuestionView } from "./protocolView";

export default function ProtocolDocument({
  title,
  version,
  text,
  note,
  onAddSuggestion,
  onEdit,
}: {
  title: string;
  version: number;
  text: string;
  note?: string;
  /** Given while the draft awaits review: adds one suggestion as the person's new version. */
  onAddSuggestion?: (id: string) => void;
  /** Given while the person may change the draft: opens it for editing. */
  onEdit?: () => void;
}) {
  const protocol = title === "Protocol" ? readProtocol(text) : null;
  return (
    <article className="document">
      <header className="doc-head">
        <div className="doc-title">
          <h2>
            {title} v{version}
          </h2>
          {onEdit && (
            <button type="button" className="secondary small" onClick={onEdit}>
              Edit
            </button>
          )}
        </div>
        {note && <p className="doc-note">{note}</p>}
      </header>
      {protocol ? <Readable protocol={protocol} onAddSuggestion={onAddSuggestion} /> : <div className="prose">{text}</div>}
      <details className="source">
        <summary>{protocol ? "YAML source" : "Source"}</summary>
        <pre data-testid="draft">{text}</pre>
      </details>
    </article>
  );
}

function Readable({ protocol, onAddSuggestion }: { protocol: ProtocolView; onAddSuggestion?: (id: string) => void }) {
  return (
    <div className="readable">
      <section className="rq">
        <h3>Review question</h3>
        <p className="question">{protocol.reviewQuestion}</p>
      </section>
      {protocol.researchQuestions.length > 0 && (
        <section className="research" aria-label="Research questions">
          <h3>
            Research questions <span className="count">{protocol.researchQuestions.length}</span>
          </h3>
          <ol className="questions">
            {protocol.researchQuestions.map((rq) => {
              const answeredBy = protocol.questions
                .filter((q) => q.serves.includes(rq.id))
                .map((q) => q.id || q.text);
              return (
                <li key={rq.id || rq.text}>
                  <div className="q-top">{rq.id && <span className="qid">{rq.id}</span>}</div>
                  <p>{rq.text}</p>
                  <p className={answeredBy.length > 0 ? "hint" : "hint warn"}>
                    {answeredBy.length > 0 ? `Answered by ${answeredBy.join(", ")}` : "No question answers this yet"}
                  </p>
                </li>
              );
            })}
          </ol>
        </section>
      )}
      <QuestionList
        title="Questions to answer from each paper"
        questions={protocol.questions.filter((q) => q.kind !== "gap")}
      />
      <QuestionList
        title="Gap questions, answered across the papers"
        hint="Synthesis answers these by looking across all the included papers."
        questions={protocol.questions.filter((q) => q.kind === "gap")}
      />
      {(protocol.inclusion.length > 0 || protocol.exclusion.length > 0) && (
        <div className="criteria">
          <CriterionList title="Include" kind="include" items={protocol.inclusion} />
          <CriterionList title="Exclude" kind="exclude" items={protocol.exclusion} />
        </div>
      )}
      {protocol.recommendation && (
        <section className="recommendation">
          <h3>Recommended review</h3>
          <p>
            <strong className="capital">{protocol.recommendation.reviewType}</strong>
            {" — "}
            {protocol.recommendation.reason}
          </p>
        </section>
      )}
      {protocol.suggestions.length > 0 && (
        <section className="suggestions" aria-label="Suggested additions">
          <h3>Suggested additions</h3>
          <p className="hint">
            Not in the protocol unless you add them.{onAddSuggestion ? "" : " They can be added while the draft awaits your review."}
          </p>
          <ul>
            {protocol.suggestions.map((s) => (
              <li key={s.id}>
                <span className="chip">{SUGGESTION_KIND[s.kind] ?? s.kind}</span>
                {s.kind === "question" && <span className="chip">{answerLabel(s.answerType)}</span>}
                <span className="suggestion-text">
                  {s.text}
                  {s.categories.length > 0 && <span className="categories"> ({s.categories.join(" · ")})</span>}
                </span>
                {onAddSuggestion && (
                  <button
                    type="button"
                    className="secondary small"
                    aria-label={`Add: ${s.text}`}
                    onClick={() => onAddSuggestion(s.id)}
                  >
                    + Add
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {protocol.clarifying.length > 0 && (
        <section className="clarify">
          <h3>Still to clarify</h3>
          <p className="hint">Answer these in your note if you send it back, or approve if they don't matter.</p>
          <ul>
            {protocol.clarifying.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function QuestionList({ title, hint, questions }: { title: string; hint?: string; questions: QuestionView[] }) {
  if (questions.length === 0) return null;
  return (
    <section aria-label={title}>
      <h3>
        {title} <span className="count">{questions.length}</span>
      </h3>
      {hint && <p className="hint">{hint}</p>}
      <ol className="questions">
        {questions.map((question) => (
          <li key={question.id || question.text}>
            <div className="q-top">
              {question.id && <span className="qid">{question.id}</span>}
              <span className="chip">{answerLabel(question.answerType)}</span>
              {question.serves.length > 0 && <span className="chip">Serves {question.serves.join(", ")}</span>}
              {question.source === "user" && <span className="chip">From you</span>}
              {question.duplicateOf && <span className="chip warn">Same as {question.duplicateOf}</span>}
            </div>
            <p>{question.text}</p>
            {question.categories.length > 0 && <p className="categories">{question.categories.join(" · ")}</p>}
          </li>
        ))}
      </ol>
    </section>
  );
}

const SUGGESTION_KIND: Record<string, string> = { question: "Question", inclusion: "Include", exclusion: "Exclude" };

function CriterionList({
  title,
  kind,
  items,
}: {
  title: string;
  kind: "include" | "exclude";
  items: { id: string; text: string }[];
}) {
  return (
    <section className={`criterion ${kind}`}>
      <h3>{title}</h3>
      {items.length === 0 ? (
        <p className="quiet">None</p>
      ) : (
        <ul className="criteria-list">
          {items.map((item) => (
            <li key={item.id || item.text}>
              <span className="mark" aria-hidden="true">
                {kind === "include" ? "✓" : "✕"}
              </span>
              <span>
                {item.id && <span className="qid">{item.id}</span>} {item.text}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
