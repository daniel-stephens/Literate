// One answer beside its evidence (SPEC §3.9 screen 4): the question, the answer and its quote on
// the left; on the right the paper's own text at the cited page with the quote highlighted, or the
// PDF at that page. The person verifies the agent's answer, corrects it (text selected in the page
// can become the quote) or marks it not reported. The highlight is display only: the badge shows
// the server's quote check, which is the record.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Paper } from "./api";
import { CHECK_HELP, CHECK_WORDS, locateQuote, pieces, quoteFragments, type AnswerFact, type Question } from "./reviewView";

export interface AnswerInput {
  found: boolean;
  answer: string;
  quote: string | null;
  page: number | null;
}

interface Props {
  slug: string;
  paper: Paper;
  question: Question;
  answer: AnswerFact | null;
  needsYou: boolean;
  inSample: boolean;
  /** An unchecked calibration answer: hidden until the person answers or asks to see it. */
  blind: boolean;
  /** The hidden answer is the person's own, given under another line of versions (#268). */
  again?: boolean;
  editable: boolean;
  named: boolean;
  busy: boolean;
  person: string;
  onClose: () => void;
  onVerify: () => void;
  onAnswer: (input: AnswerInput) => void;
  onStep: (step: 1 | -1) => void;
}

type Pane = "text" | "pdf";

export default function EvidencePanel(props: Props) {
  const { slug, paper, question, answer: given, needsYou, inSample, blind, again = false, editable, named, busy, onClose, onVerify, onAnswer, onStep } = props;
  const [revealed, setRevealed] = useState(false);
  const hidden = blind && !revealed;
  const answer = hidden ? null : given; // nothing of a hidden answer is used: not its text, quote or page
  const [pages, setPages] = useState<{ page: number; text: string }[] | null>(null);
  const [pagesError, setPagesError] = useState<string | null>(null);
  const [pane, setPane] = useState<Pane>("text");
  const [editing, setEditing] = useState<AnswerInput | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  const textPane = useRef<HTMLDivElement>(null);
  const pressedOutside = useRef(false); // a selection dragged out of the panel must not close it

  useEffect(() => {
    close.current?.focus();
  }, []);

  useEffect(() => {
    let live = true;
    api
      .pages(slug, paper.id)
      .then((loaded) => {
        if (live) setPages(loaded.pages);
      })
      .catch((err: Error) => {
        if (live) setPagesError(err.message);
      });
    return () => {
      live = false;
    };
  }, [slug, paper.id]);

  const located = useMemo(
    () => (pages && answer?.found && answer.quote && answer.page ? locateQuote(pages, answer.quote, answer.page) : null),
    [pages, answer],
  );
  const [page, setPage] = useState<number | null>(null);
  const shown = page ?? located?.page ?? answer?.page ?? pages?.[0]?.page ?? 1; // a hidden answer's page stays hidden too
  const shownText = pages?.find((p) => p.page === shown)?.text ?? null;
  const ranges = located && located.page === shown ? located.ranges : [];
  const fragments = answer?.quote ? quoteFragments(answer.quote).length : 0;
  const partly = located !== null && located.ranges.length < fragments;
  const last = pages && pages.length > 0 ? pages[pages.length - 1].page : shown;

  useEffect(() => {
    const mark = textPane.current?.querySelector("mark");
    if (mark && typeof mark.scrollIntoView === "function") mark.scrollIntoView({ block: "center" });
  }, [shown, ranges.length, pane]);

  /** The text selected in the page pane becomes the quote, on the page shown. */
  function takeSelection() {
    const selection = window.getSelection();
    const text = selection?.toString().trim() ?? "";
    if (!text || !textPane.current || !selection?.anchorNode || !textPane.current.contains(selection.anchorNode)) return;
    setEditing((now) => ({
      found: true,
      answer: now?.answer ?? (answer?.found ? answer.answer : ""),
      quote: text,
      page: shown,
    }));
  }

  const canVerify = editable && answer !== null && answer.source === "agent";
  const startAnswer = () =>
    setEditing({
      found: true,
      answer: answer?.found ? answer.answer : "",
      quote: answer?.quote ?? "",
      page: answer?.page ?? shown,
    });
  return (
    <div
      className="viewer-backdrop"
      onMouseDown={(event) => {
        pressedOutside.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (pressedOutside.current && event.target === event.currentTarget) onClose();
      }}
    >
      <aside
        className="viewer evidence"
        role="dialog"
        aria-modal="true"
        aria-label={`${question.id} for ${paper.title}`}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="viewer-head">
          <div>
            <p className="eyebrow">
              {question.id} · {paper.title}
            </p>
            <h2>{question.text}</h2>
          </div>
          <div className="evidence-nav">
            <button type="button" className="secondary small" onClick={() => onStep(-1)} title="Previous answer that needs you (k)">
              ← Previous
            </button>
            <button type="button" className="secondary small" onClick={() => onStep(1)} title="Next answer that needs you (j)">
              Next →
            </button>
            <button ref={close} type="button" className="secondary small" onClick={onClose}>
              Close
            </button>
          </div>
        </header>
        <div className="evidence-body">
          <section className="evidence-answer" aria-label="The answer">
            {(needsYou || inSample) && (
              <p className="screen-flags">
                {inSample && <span className="chip">Calibration paper</span>}
                {needsYou && <span className="chip warn">Needs your check</span>}
              </p>
            )}
            {hidden ? (
              <div className="blind">
                {again ? (
                  <p>
                    Answer this again. Your earlier answer was given under another version of the protocol, not on this
                    calibration paper, so it is hidden and does not count toward the calibration until you give it here.
                  </p>
                ) : (
                  <p>
                    The agent's answer is hidden until you answer. This is a calibration paper: your own answer is what
                    the agent is measured against. Find the passage in the text, select it, and use it as your quote.
                  </p>
                )}
                <button type="button" className="secondary small" onClick={() => setRevealed(true)}>
                  {again ? "Show your earlier answer" : "Show the agent's answer"}
                </button>
              </div>
            ) : answer === null ? (
              <p className="quiet">No answer yet. Run the review agent, or answer it yourself.</p>
            ) : (
              <>
                <p className="answer-text">{answer.found ? answer.answer : "Not reported in the paper"}</p>
                {answer.found && answer.quote && (
                  <blockquote className="quote">
                    “{answer.quote}”<span className="hint"> p. {answer.page}</span>
                  </blockquote>
                )}
                {answer.quote_check && (
                  <p className={`check-line ${answer.quote_check}`}>
                    <span className={`qc ${answer.quote_check}`}>{CHECK_WORDS[answer.quote_check]}</span>{" "}
                    {CHECK_HELP[answer.quote_check]}
                  </p>
                )}
                <p className="hint">
                  {answer.source === "agent"
                    ? "The agent's answer. Not checked by a person yet."
                    : `Checked by ${answer.verified_by ?? answer.by}.`}
                </p>
              </>
            )}
            {editable && editing === null && (
              <div className="actions">
                {canVerify && (
                  <button type="button" className="approve" disabled={!named || busy} onClick={onVerify}>
                    Verify <kbd aria-hidden="true">v</kbd>
                  </button>
                )}
                <button type="button" className={hidden ? "" : "secondary"} disabled={!named || busy} onClick={startAnswer}>
                  {hidden || answer === null ? "Answer it yourself" : "Correct"}
                </button>
                <button
                  type="button"
                  className="secondary"
                  disabled={!named || busy}
                  onClick={() => onAnswer({ found: false, answer: "", quote: null, page: null })}
                >
                  Not reported
                </button>
              </div>
            )}
            {editing !== null && (
              <Correction
                question={question}
                value={editing}
                busy={busy}
                named={named}
                onChange={setEditing}
                onCancel={() => setEditing(null)}
                onSave={() => onAnswer(editing)}
              />
            )}
            {!named && editable && <p className="hint">Enter your name at the top to check answers.</p>}
            {/* a note can be written at any checkpoint (ProjectFlow.write_note), also after approval */}
            <Note slug={slug} paper={paper.id} person={props.person} editable={named} />
          </section>

          <section className="evidence-source" aria-label="The paper">
            <nav className="viewer-tabs" role="tablist" aria-label="View">
              <button type="button" role="tab" aria-selected={pane === "text"} className={pane === "text" ? "chosen" : undefined} onClick={() => setPane("text")}>
                Text
              </button>
              {paper.has_pdf !== false && (
                <button type="button" role="tab" aria-selected={pane === "pdf"} className={pane === "pdf" ? "chosen" : undefined} onClick={() => setPane("pdf")}>
                  PDF
                </button>
              )}
              <span className="page-steps">
                <button type="button" className="secondary small" aria-label="Previous page" disabled={shown <= 1} onClick={() => setPage(shown - 1)}>
                  ‹
                </button>
                <span>
                  Page {shown}
                  {pages ? ` of ${last}` : ""}
                </span>
                <button type="button" className="secondary small" aria-label="Next page" disabled={shown >= last} onClick={() => setPage(shown + 1)}>
                  ›
                </button>
              </span>
            </nav>
            {answer?.found && pages !== null && (
              <p className={`locate${located ? "" : " missing"}`} role="status">
                {located === null
                  ? `The quote could not be found on page ${answer.page} or the pages next to it in the extracted text.`
                  : located.page !== answer.page
                    ? `Found on page ${located.page}, not the cited page ${answer.page}.`
                    : located.page === shown
                      ? partly
                        ? `${located.ranges.length} of the quote's ${fragments} pieces are highlighted below; read around them.`
                        : "The quote is highlighted below."
                      : null}
              </p>
            )}
            {pane === "pdf" ? (
              <iframe key={shown} title={`PDF of ${paper.title}`} className="viewer-pdf" src={`${api.pdfUrl(slug, paper.id)}#page=${shown}`} />
            ) : (
              <div className="page-text" ref={textPane}>
                {pagesError ? (
                  <p className="error">{pagesError}</p>
                ) : shownText === null ? (
                  <p className="quiet">{pages === null ? "Loading the text…" : "No text for this page."}</p>
                ) : (
                  <p>
                    {pieces(shownText, ranges).map((piece, i) => (piece.mark ? <mark key={i}>{piece.text}</mark> : <span key={i}>{piece.text}</span>))}
                  </p>
                )}
              </div>
            )}
            {editable && pane === "text" && (
              <p className="hint select-hint">
                Select a passage in the text, then{" "}
                <button type="button" className="secondary small" disabled={!named} onMouseDown={(e) => e.preventDefault()} onClick={takeSelection}>
                  Use selected text as the quote
                </button>
              </p>
            )}
          </section>
        </div>
      </aside>
    </div>
  );
}

function Correction({
  question,
  value,
  busy,
  named,
  onChange,
  onCancel,
  onSave,
}: {
  question: Question;
  value: AnswerInput;
  busy: boolean;
  named: boolean;
  onChange: (value: AnswerInput) => void;
  onCancel: () => void;
  onSave: () => void;
}) {
  const set = (changes: Partial<AnswerInput>) => onChange({ ...value, ...changes });
  const ready = value.answer.trim() !== "" && (value.quote ?? "").trim() !== "" && (value.page ?? 0) >= 1;
  return (
    <form
      className="correction"
      aria-label="Your answer"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready && named && !busy) onSave();
      }}
    >
      <label>
        Answer
        {question.answer_type === "category" ? (
          <select aria-label="Answer" value={value.answer} onChange={(e) => set({ answer: e.target.value })}>
            <option value="">Choose…</option>
            {question.categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        ) : question.answer_type === "yes_no" ? (
          <select aria-label="Answer" value={value.answer} onChange={(e) => set({ answer: e.target.value })}>
            <option value="">Choose…</option>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
        ) : (
          <input
            aria-label="Answer"
            inputMode={question.answer_type === "number" ? "decimal" : undefined}
            value={value.answer}
            onChange={(e) => set({ answer: e.target.value })}
          />
        )}
      </label>
      <label>
        Quote
        <textarea aria-label="Quote" rows={3} value={value.quote ?? ""} onChange={(e) => set({ quote: e.target.value })} />
      </label>
      <label className="page-field">
        Page
        <input
          aria-label="Page"
          type="number"
          min={1}
          value={value.page ?? ""}
          onChange={(e) => set({ page: e.target.value === "" ? null : Number(e.target.value) })}
        />
      </label>
      <p className="hint">Your answer is quote-checked against the page like the agent's.</p>
      <div className="actions">
        <button type="submit" disabled={!ready || !named || busy}>
          Save my answer
        </button>
        <button type="button" className="secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function Note({ slug, paper, person, editable }: { slug: string; paper: string; person: string; editable: boolean }) {
  const [text, setText] = useState<string | null>(null);
  const [saved, setSaved] = useState<string>("");
  const [state, setState] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api
      .note(slug, paper)
      .then((loaded) => {
        if (!live) return;
        setText((loaded.text ?? "").trimEnd());
        setSaved((loaded.text ?? "").trimEnd());
      })
      .catch((err: Error) => {
        if (live) setState(err.message);
      });
    return () => {
      live = false;
    };
  }, [slug, paper]);

  if (text === null) return null;
  return (
    <details className="paper-note" open={saved !== ""}>
      <summary>Your note on this paper{saved !== "" ? "" : " (none yet)"}</summary>
      <textarea aria-label="Note on this paper" rows={3} value={text} disabled={!editable} onChange={(e) => setText(e.target.value)} />
      <div className="actions">
        <button
          type="button"
          className="secondary small"
          disabled={!editable || text === saved}
          onClick={() => {
            api
              .saveNote(slug, person.trim(), paper, text)
              .then(() => {
                setSaved(text);
                setState("Saved.");
              })
              .catch((err: Error) => setState(err.message));
          }}
        >
          Save note
        </button>
        {state && <span className="hint">{state}</span>}
      </div>
    </details>
  );
}
