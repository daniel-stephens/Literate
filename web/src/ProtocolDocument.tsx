import { answerLabel, readProtocol, type ProtocolView } from "./protocolView";

export default function ProtocolDocument({
  title,
  version,
  text,
  note,
}: {
  title: string;
  version: number;
  text: string;
  note?: string;
}) {
  const protocol = title === "Protocol" ? readProtocol(text) : null;
  return (
    <article className="document">
      <header className="doc-head">
        <h2>
          {title} v{version}
        </h2>
        {note && <p className="doc-note">{note}</p>}
      </header>
      {protocol ? <Readable protocol={protocol} /> : <div className="prose">{text}</div>}
      <details className="source">
        <summary>{protocol ? "YAML source" : "Source"}</summary>
        <pre data-testid="draft">{text}</pre>
      </details>
    </article>
  );
}

function Readable({ protocol }: { protocol: ProtocolView }) {
  return (
    <div className="readable">
      <section className="rq">
        <h3>Review question</h3>
        <p className="question">{protocol.reviewQuestion}</p>
      </section>
      {protocol.questions.length > 0 && (
        <section>
          <h3>
            Questions to answer from each paper <span className="count">{protocol.questions.length}</span>
          </h3>
          <ol className="questions">
            {protocol.questions.map((question) => (
              <li key={question.id || question.text}>
                <div className="q-top">
                  {question.id && <span className="qid">{question.id}</span>}
                  <span className="chip">{answerLabel(question.answerType)}</span>
                  {question.source === "user" && <span className="chip">From you</span>}
                  {question.duplicateOf && <span className="chip warn">Same as {question.duplicateOf}</span>}
                </div>
                <p>{question.text}</p>
                {question.categories.length > 0 && (
                  <p className="categories">{question.categories.join(" · ")}</p>
                )}
              </li>
            ))}
          </ol>
        </section>
      )}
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
