// The paper viewer: a drawer over the page. An uploaded paper shows its PDF (with a page jump) and
// the text extracted from each page; any paper shows its details, abstract and links. Papers from
// a search or a citation lookup are records only: the database gave no PDF, so the viewer links to
// the source and to an open-access copy when the database named one.
import { useEffect, useRef, useState } from "react";
import { api, type Paper } from "./api";
import { connectorLabel } from "./reviewConfig";

interface Props {
  slug: string;
  paper: Paper;
  /** The paper is in the library, so the server has its whole record (and maybe its PDF). */
  inLibrary: boolean;
  onClose: () => void;
}

type Tab = "pdf" | "text" | "details";

export default function PaperViewer({ slug, paper: given, inLibrary, onClose }: Props) {
  const [paper, setPaper] = useState<Paper>(given);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>(given.has_pdf ? "pdf" : "details");
  const [page, setPage] = useState(1);
  const [pageText, setPageText] = useState("1");
  const [pages, setPages] = useState<{ page: number; text: string }[] | null>(null);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    close.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (!inLibrary) return;
    let current = true;
    api
      .paper(slug, given.id)
      .then((loaded) => {
        if (!current) return;
        setPaper(loaded);
        // the whole record decides: a PDF found opens it, none found leaves the PDF tab
        if (loaded.has_pdf && !given.has_pdf) setTab("pdf");
        if (!loaded.has_pdf) setTab((current) => (current === "pdf" ? "details" : current));
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, given.id, given.has_pdf, inLibrary]);

  useEffect(() => {
    if (tab !== "text" || pages !== null) return;
    let current = true;
    api
      .pages(slug, paper.id)
      .then((loaded) => {
        if (current) setPages(loaded.pages);
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, paper.id, tab, pages]);

  /** Show page ``text`` (kept within the paper's pages); the field shows where the viewer is. */
  function goTo(text: string) {
    const wanted = Math.round(Number(text));
    const last = paper.pages ?? Number.POSITIVE_INFINITY;
    const next = Number.isFinite(wanted) && wanted >= 1 ? Math.min(wanted, last) : page;
    setPage(next);
    setPageText(String(next));
  }

  const tabs: { id: Tab; label: string }[] = [
    ...(paper.has_pdf ? [{ id: "pdf" as const, label: "PDF" }] : []),
    ...(paper.has_text ? [{ id: "text" as const, label: "Text" }] : []),
    { id: "details", label: "Details" },
  ];
  const doi = paper.doi ? `https://doi.org/${paper.doi}` : null;

  return (
    <div className="viewer-backdrop" onClick={onClose}>
      <aside
        className="viewer"
        role="dialog"
        aria-modal="true"
        aria-label={paper.title}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="viewer-head">
          <div>
            <h2>{paper.title}</h2>
            <p className="hint">
              {[
                paper.authors && paper.authors.length > 0
                  ? paper.authors.slice(0, 3).join(", ") + (paper.authors.length > 3 ? " et al." : "")
                  : null,
                paper.year,
                paper.venue,
                origin(paper),
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
          </div>
          <button ref={close} type="button" className="secondary small" onClick={onClose}>
            Close
          </button>
        </header>
        <nav className="viewer-tabs" role="tablist" aria-label="View">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={tab === t.id ? "chosen" : undefined}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
          {tab === "pdf" && (
            <label className="page-jump">
              Page
              <input
                type="number"
                min={1}
                max={paper.pages ?? undefined}
                value={pageText}
                aria-label="Page"
                onChange={(e) => setPageText(e.target.value)}
                onBlur={() => goTo(pageText)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") goTo(pageText);
                }}
              />
              {paper.pages ? <span className="hint">of {paper.pages}</span> : null}
            </label>
          )}
        </nav>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="viewer-body">
          {tab === "pdf" && (
            <iframe
              key={page}
              title={`PDF of ${paper.title}`}
              className="viewer-pdf"
              src={`${api.pdfUrl(slug, paper.id)}#page=${page}`}
            />
          )}
          {tab === "text" &&
            (pages === null ? (
              <p className="quiet">Loading the text…</p>
            ) : (
              <ol className="viewer-pages">
                {pages.map((p) => (
                  <li key={p.page}>
                    <h3>Page {p.page}</h3>
                    <p>{p.text}</p>
                  </li>
                ))}
              </ol>
            ))}
          {tab === "details" && (
            <div className="viewer-details">
              {!paper.has_pdf && (
                <p className="doc-note">
                  {inLibrary
                    ? "No PDF was uploaded for this paper; the record came from a database."
                    : "This is the record the database returned. It has no PDF in Literate."}
                </p>
              )}
              <h3>Abstract</h3>
              <p>{paper.abstract || "The database gave no abstract."}</p>
              <ul className="viewer-links">
                {doi && (
                  <li>
                    <a href={doi} target="_blank" rel="noreferrer">
                      DOI {paper.doi}
                    </a>
                  </li>
                )}
                {paper.url && (
                  <li>
                    <a href={paper.url} target="_blank" rel="noreferrer">
                      Open at the source
                    </a>
                  </li>
                )}
                {paper.pdf_url && (
                  <li>
                    <a href={paper.pdf_url} target="_blank" rel="noreferrer">
                      Open-access PDF
                    </a>
                  </li>
                )}
              </ul>
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}

/** Where a paper came from, in words. */
export function origin(paper: Paper): string | null {
  const via = paper.found_via ?? "";
  if (via === "upload" || paper.source === "upload") return "Uploaded";
  if (via === "snowball" || via.startsWith("snowball:")) return `Snowball (${connectorLabel(paper.source ?? "")})`;
  if (paper.source) return connectorLabel(paper.source);
  return null;
}
