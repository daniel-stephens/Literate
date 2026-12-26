// A paper's own text or PDF, at the page an answer cites with its quote highlighted (SPEC §3.9
// screen 4). Text selected in the page can become a person's quote. The highlight is display only:
// the server's quote check is the record.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Paper } from "./api";
import { locateQuote, pieces, quoteFragments, type AnswerFact } from "./reviewView";

type Pane = "text" | "pdf";

interface Props {
  slug: string;
  paper: Paper;
  /** The answer whose quote to find; null shows the paper with nothing marked. */
  answer: AnswerFact | null;
  /** Which answer is chosen when `answer` is null because it is hidden, so a page turned by hand is
   * not carried from one hidden answer to the next. Nothing of the answer itself. */
  choice?: string;
  /** The person may take a selection as a quote (the stage is open to edits). */
  canTake: boolean;
  /** The person has given their name; without it the take button is disabled. */
  named: boolean;
  /** Told the page on show, so an answer can start from it. */
  onShown?: (page: number) => void;
  /** The text selected in the page, to use as a quote on that page. */
  onTake: (text: string, page: number) => void;
}

/** The paper's text or PDF at the page `answer` cites, its quote highlighted; a page turned by hand
 * holds until another answer, or the same answer with another quote or page, is shown. */
export default function PaperSource({ slug, paper, answer, choice, canTake, named, onShown, onTake }: Props) {
  const [pages, setPages] = useState<{ page: number; text: string }[] | null>(null);
  const [pagesError, setPagesError] = useState<string | null>(null);
  const [pane, setPane] = useState<Pane>("text");
  const [turned, setTurned] = useState<{ answer: string; page: number } | null>(null);
  const textPane = useRef<HTMLDivElement>(null);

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
  // the answer's identity and its quote's place: a page turned by hand holds while they stay (a
  // reload builds equal, new objects) and is left when they change, also after a saved correction
  const chosen = answer ? JSON.stringify([answer.paper_id, answer.question_id, answer.quote, answer.page]) : `hidden ${choice ?? ""}`;
  const page = turned !== null && turned.answer === chosen ? turned.page : null;
  const setPage = (next: number) => setTurned({ answer: chosen, page: next });
  const shown = page ?? located?.page ?? answer?.page ?? pages?.[0]?.page ?? 1; // a hidden answer's page stays hidden too
  const shownText = pages?.find((p) => p.page === shown)?.text ?? null;
  const ranges = located && located.page === shown ? located.ranges : [];
  const fragments = answer?.quote ? quoteFragments(answer.quote).length : 0;
  const partly = located !== null && located.ranges.length < fragments;
  const last = pages && pages.length > 0 ? pages[pages.length - 1].page : shown;

  useEffect(() => {
    onShown?.(shown);
  }, [shown, onShown]);

  // within the text pane only: the answers beside it must not move
  useEffect(() => {
    const scroller = textPane.current;
    const mark = scroller?.querySelector("mark");
    if (!scroller || !mark) return;
    const from = scroller.getBoundingClientRect();
    const to = mark.getBoundingClientRect();
    scroller.scrollTop += to.top - from.top - (scroller.clientHeight - to.height) / 2;
  }, [shown, ranges.length, pane, chosen]);

  /** The text selected in the page pane becomes the quote, on the page shown. */
  function takeSelection() {
    const selection = window.getSelection();
    const text = selection?.toString().trim() ?? "";
    if (!text || !textPane.current || !selection?.anchorNode || !textPane.current.contains(selection.anchorNode)) return;
    onTake(text, shown);
  }

  return (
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
        // it scrolls and may hold no control: a stop of its own, so the keyboard can reach it and
        // scroll, also inside a panel that keeps Tab (#762)
        <div className="page-text" ref={textPane} tabIndex={0} role="region" aria-label={`Text of ${paper.title}, page ${shown}`}>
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
      {canTake && pane === "text" && (
        <p className="hint select-hint">
          Select a passage in the text, then{" "}
          <button type="button" className="secondary small" disabled={!named} onMouseDown={(e) => e.preventDefault()} onClick={takeSelection}>
            Use selected text as the quote
          </button>
        </p>
      )}
    </section>
  );
}
