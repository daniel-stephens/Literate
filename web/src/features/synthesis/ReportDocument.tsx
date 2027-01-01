// The synthesis report as a document (H5-14): headings, paragraphs and lists from reportView, each
// citation a short author-year link. A citation opens a panel beside the text with that paper's
// answers, each with its quote, page and quote check, so a claim can be checked against its
// evidence without leaving the report; Open the paper shows the paper itself. The summary, Methods
// and Overview stay open; each other section and the References fold (H5-16). Where there is room a
// contents list stands at its left (#1032).
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, type Citation, type Paper } from "../../api";
import { METHODS_HEADING, OVERVIEW_HEADING, REFERENCES_HEADING } from "./reportHeadings";
import PaperViewer from "../../PaperViewer";
import "./ReportDocument.css";
import { readReport, type Block, type EvidenceLine, type Inline } from "./reportView";
import { REPORT_CHECK_WORDS } from "../../reviewView";

interface Props {
  slug: string;
  version: number;
  text: string;
  citations: Citation[];
}

export default function ReportDocument({ slug, version, text, citations }: Props) {
  const report = useMemo(() => readReport(text), [text]);
  const byKey = useMemo(() => new Map(citations.map((c) => [c.key, c])), [citations]);
  const [open, setOpen] = useState<Citation | null>(null);
  const [viewing, setViewing] = useState<Paper | null>(null);

  const from = useRef<HTMLElement | null>(null); // the citation the evidence was opened from
  const cite = (key: string, clicked?: HTMLElement) => {
    from.current = clicked ?? null;
    setOpen(byKey.get(key) ?? null);
  };
  // Stacked, the evidence sticks to the top of the view and can sit over the citation it was
  // opened from (#726): once it is drawn, bring the citation clear of it. `.cite` has a scroll
  // margin as tall as the panel in that layout only (index.css); beside the report the page moves
  // only if the narrower text has carried the citation out of view.
  const openKey = open?.key ?? null;
  useEffect(() => {
    if (openKey !== null) from.current?.scrollIntoView?.({ block: "nearest" });
  }, [openKey]);
  const close = useCallback(() => setOpen(null), []); // stable, so the panel's key listener stays put
  const parts = useMemo(() => sections([...report.body, ...referencesOf(report.appendix)]), [report]);
  const doc = useRef<HTMLElement>(null);
  /** Opens the section `i`, brings it to the top and moves the focus to it. */
  function goTo(i: number) {
    const head = doc.current?.querySelector<HTMLElement>(`[data-section="${i}"]`);
    if (!head) return;
    const fold = head.closest("details");
    if (fold) fold.open = true;
    head.focus({ preventScroll: true });
    head.scrollIntoView?.({ block: "start" });
  }
  const linking = { byKey, onCite: cite, open: open?.key ?? null };
  return (
    // .report-area is the container the layout measures (index.css): the work area, not the window
    <div className="report-area">
      <div className={`report-layout${open ? " with-panel" : ""}`}>
        {parts.filter((part) => part.head !== null).length > 1 && (
          <nav className="report-contents" aria-label="In this report">
            <ol>
              {parts.map((part, i) => part.head && (
                <li key={i}>
                  <button type="button" onClick={() => goTo(i)}>
                    {plain(part.head.inlines) + countOf(part)}
                  </button>
                </li>
              ))}
            </ol>
          </nav>
        )}
        <article ref={doc} className="report-doc" aria-label={`Report v${version}`}>
          <p className="eyebrow">Report v{version}</p>
          {/* the summary reads at a glance; each question and the references open on a click */}
          {parts.map((section, i) =>
            section.head === null || ALWAYS_OPEN.has(plain(section.head.inlines)) ? (
              <Fragment key={i}>
                {section.head && (
                  <h3 className="report-h2" data-section={i} tabIndex={-1}>
                    <Inlines pieces={section.head.inlines} {...linking} />
                  </h3>
                )}
                <Blocks blocks={section.blocks} {...linking} />
              </Fragment>
            ) : (
              <details key={i} className="report-section">
                <summary data-section={i}>
                  {/* still a heading, so the questions stay in the page's outline */}
                  <h2 className="report-section-title">
                    <Inlines pieces={section.head.inlines} {...linking} />
                    {countOf(section)}
                  </h2>
                </summary>
                <Blocks blocks={section.blocks} {...linking} />
              </details>
            ),
          )}
        </article>
        {open && (
          <EvidenceAside
            key={open.key}
            slug={slug}
            citation={open}
            lines={report.evidence[open.key] ?? []}
            viewerOpen={viewing !== null}
            onView={setViewing}
            onClose={close}
          />
        )}
        {/* on <body>: inside the sticky panel the viewer would sit under the decision dock */}
        {viewing &&
          createPortal(
            <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} />,
            document.body,
          )}
      </div>
    </div>
  );
}

interface Linking {
  byKey: Map<string, Citation>;
  /** `clicked` is the citation pressed, so the page can keep it in view. */
  onCite: (key: string, clicked?: HTMLElement) => void;
  open: string | null;
}

function Blocks({ blocks, ...linking }: { blocks: Block[] } & Linking) {
  return (
    <>
      {blocks.map((block, i) => {
        if (block.kind === "heading") {
          const Tag = (`h${Math.min(block.level + 1, 6)}`) as "h2" | "h3" | "h4" | "h5" | "h6";
          return (
            <Tag key={i} className={`report-h${block.level}`}>
              <Inlines pieces={block.inlines} {...linking} />
            </Tag>
          );
        }
        if (block.kind === "list") {
          return (
            <ul key={i}>
              {block.items.map((item, j) => (
                <li key={j}>
                  <Inlines pieces={item} {...linking} />
                </li>
              ))}
            </ul>
          );
        }
        if (block.kind === "table") {
          return (
            <div key={i} className="wide-table report-table">
              <table className="data">
                <thead>
                  <tr>
                    {block.head.map((cell, j) => (
                      <th key={j} scope="col">
                        <Inlines pieces={cell} {...linking} />
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {block.rows.map((row, j) => (
                    <tr key={j}>
                      {row.map((cell, k) => (
                        <td key={k}>
                          <Inlines pieces={cell} {...linking} />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        return (
          <p key={i}>
            <Inlines pieces={block.inlines} {...linking} />
          </p>
        );
      })}
    </>
  );
}

function Inlines({ pieces, ...linking }: { pieces: Inline[] } & Linking) {
  return (
    <>
      {pieces.map((piece, i) => {
        if (piece.kind === "text") return <Fragment key={i}>{piece.text}</Fragment>;
        if (piece.kind === "strong") {
          return (
            <strong key={i}>
              <Inlines pieces={piece.children} {...linking} />
            </strong>
          );
        }
        if (piece.kind === "em") {
          return (
            <em key={i}>
              <Inlines pieces={piece.children} {...linking} />
            </em>
          );
        }
        return <Cite key={i} keys={piece.keys} {...linking} />;
      })}
    </>
  );
}

function Cite({ keys, byKey, onCite, open }: { keys: string[] } & Linking) {
  if (!keys.some((key) => byKey.has(key))) return <>[{keys.join("; ")}]</>; // not a citation we know
  // a known key is a link; an unknown one in the same group shows as written
  return (
    <span className="cite-group">
      {keys.map((key, i) => {
        const citation = byKey.get(key);
        return (
          <Fragment key={key}>
            {i > 0 && "; "}
            {citation ? (
              <button
                type="button"
                className={`cite${open === key ? " open" : ""}`}
                title={citation.title}
                aria-pressed={open === key}
                onClick={(event) => onCite(key, event.currentTarget)}
              >
                {citation.label}
              </button>
            ) : (
              `[${key}]`
            )}
          </Fragment>
        );
      })}
    </span>
  );
}

function EvidenceAside({
  slug,
  citation,
  lines,
  viewerOpen,
  onView,
  onClose,
}: {
  slug: string;
  citation: Citation;
  lines: EvidenceLine[];
  /** The paper viewer is open: it takes Escape first. */
  viewerOpen: boolean;
  onView: (paper: Paper) => void;
  onClose: () => void;
}) {
  const [paper, setPaper] = useState<Paper | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api
      .paper(slug, citation.paper_id)
      .then((loaded) => live && setPaper(loaded))
      .catch((err: Error) => live && setError(err.message));
    return () => {
      live = false;
    };
  }, [slug, citation.paper_id]);

  useEffect(() => {
    if (viewerOpen) return; // the paper viewer takes Escape first
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || elsewhere(event.target)) return;
      onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [viewerOpen, onClose]);

  return (
    <aside className="evidence-aside" aria-label={`Evidence from ${citation.label}`}>
      <header>
        <p className="eyebrow">{citation.label}</p>
        <h2>{citation.title}</h2>
        {paper?.authors && paper.authors.length > 0 && <p className="hint">{paper.authors.join(", ")}</p>}
        <button type="button" className="secondary small close" onClick={onClose}>
          Close
        </button>
      </header>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {lines.length === 0 ? (
        <p className="hint">The report lists no answers for this paper.</p>
      ) : (
        <EvidenceList lines={lines} />
      )}
      <button type="button" disabled={paper === null} onClick={() => paper && onView(paper)}>
        Open the paper
      </button>
    </aside>
  );
}

/** Escape typed in a field, or in another dialog (the chat), is not for the panel. */
function elsewhere(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return true;
  return target.closest("[role=dialog]") !== null;
}

/** A cited paper's answers as the report states them: each answer, its quote, page and quote check. */
function EvidenceList({ lines }: { lines: EvidenceLine[] }) {
  return (
    <ol className="evidence-lines">
      {lines.map((line, i) => (
        <li key={i}>
          {line.raw !== null ? (
            <p>{line.raw}</p>
          ) : (
            <>
              <p className="evidence-q">
                <span className="crit-id">{line.question}</span>{" "}
                {line.answer ?? <span className="quiet">{line.source ? "Not reported" : "No answer"}</span>}
              </p>
              {line.quote && (
                <blockquote>
                  “{line.quote}”
                  <footer>
                    p. {line.page}
                    {line.check && (
                      <span className={`qc ${line.check}`}>{REPORT_CHECK_WORDS[line.check] ?? line.check}</span>
                    )}
                    {line.source && <span className="quiet">by {line.source}</span>}
                  </footer>
                </blockquote>
              )}
            </>
          )}
        </li>
      ))}
    </ol>
  );
}

/** The report's sections shown open: the methods and the overview. */
const ALWAYS_OPEN = new Set([METHODS_HEADING, OVERVIEW_HEADING]);

interface Section {
  head: Extract<Block, { kind: "heading" }> | null;
  blocks: Block[];
}

/** How many references there are, after that section's title; nothing for the others. */
function countOf({ head, blocks }: Section): string {
  return head !== null && plain(head.inlines) === REFERENCES_HEADING ? ` (${countItems(blocks)})` : "";
}

/** The blocks split at each level-2 heading; what comes before the first has no head. */
function sections(blocks: Block[]): Section[] {
  const out: Section[] = [{ head: null, blocks: [] }];
  for (const block of blocks) {
    if (block.kind === "heading" && block.level === 2) out.push({ head: block, blocks: [] });
    else out[out.length - 1].blocks.push(block);
  }
  return out.filter((s) => s.head !== null || s.blocks.length > 0);
}

function plain(inlines: Inline[]): string {
  return inlines.map((i) => (i.kind === "text" ? i.text : "children" in i ? plain(i.children) : "")).join("").trim();
}

function countItems(blocks: Block[]): number {
  return blocks.reduce((n, b) => n + (b.kind === "list" ? b.items.length : 0), 0);
}

/** The References section of the appendix: its heading and what follows, without the Evidence before it. */
function referencesOf(blocks: Block[]): Block[] {
  const start = blocks.findIndex(
    (b) => b.kind === "heading" && b.level === 2 && plain(b.inlines) === REFERENCES_HEADING,
  );
  return start === -1 ? [] : blocks.slice(start);
}

