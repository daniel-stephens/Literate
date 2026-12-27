// The paper viewer: a drawer over the page. An uploaded paper shows its PDF (with a page jump) and
// the text extracted from each page; any paper shows its details, abstract and links. Papers from
// a search or a citation lookup are records only: the database gave no PDF, so the viewer links to
// the source and to an open-access copy when the database named one.
import { useContext, useEffect, useRef, useState } from "react";
import { Held, Refused, useCanAct, cannot } from "./access";
import { onTop, TabEdge, useFocusBack, useTabInside } from "./components/focus";
import { api, PAPER_CHANGED, type Paper } from "./api";
import { connectorLabel } from "./reviewConfig";

interface Props {
  slug: string;
  paper: Paper;
  /** The paper is in the library, so the server has its whole record (and maybe its PDF). */
  inLibrary: boolean;
  onClose: () => void;
  /** Who is looking: given, a paper in the library can have its abstract typed in or corrected. */
  person?: string;
}

type Tab = "pdf" | "text" | "details";

export default function PaperViewer({ slug, paper: given, inLibrary, onClose, person }: Props) {
  const [paper, setPaper] = useState<Paper>(given);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>(given.has_pdf ? "pdf" : "details");
  const [page, setPage] = useState(1);
  const [pageText, setPageText] = useState("1");
  const [pages, setPages] = useState<{ page: number; text: string }[] | null>(null);
  const close = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  // an abstract being typed: Escape and a click outside do not close the viewer and lose it
  const typing = useRef(false);
  const frame = useRef<HTMLIFrameElement>(null);
  const toFrame = useRef(false); // Tab was pressed on a new page number: focus the frame once it is drawn
  // the abstract being typed lives here, so it survives a look at the PDF or Text tab
  const [draft, setDraft] = useState<string | null>(null);
  useEffect(() => {
    typing.current = draft !== null && draft.trim() !== (paper.abstract?.trim() ?? "");
  }, [draft, paper.abstract]);

  // It is a modal panel: closing gives focus back to what opened it, and Tab stays inside (#762).
  useFocusBack();
  useTabInside(panel, close);
  // once, when the viewer opens: a parent's re-render must not take the focus from the abstract box
  useEffect(() => close.current?.focus(), []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !typing.current && onTop(panel.current)) onClose();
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
    const next = pageOf(text);
    setPage(next);
    setPageText(String(next));
  }

  /** The page ``text`` asks for, kept within the paper's pages; the page shown when it names none. */
  function pageOf(text: string): number {
    const wanted = Math.round(Number(text));
    const last = paper.pages ?? Number.POSITIVE_INFINITY;
    return Number.isFinite(wanted) && wanted >= 1 ? Math.min(wanted, last) : page;
  }

  useEffect(() => {
    if (!toFrame.current) return;
    toFrame.current = false;
    frame.current?.focus();
  }, [page]);

  const tabs: { id: Tab; label: string }[] = [
    ...(paper.has_pdf ? [{ id: "pdf" as const, label: "PDF" }] : []),
    ...(paper.has_text ? [{ id: "text" as const, label: "Text" }] : []),
    { id: "details", label: "Details" },
  ];
  const doi = paper.doi ? `https://doi.org/${paper.doi}` : null;

  return (
    <div className="viewer-backdrop" onClick={() => !typing.current && onClose()}>
      <aside
        ref={panel}
        className="viewer"
        role="dialog"
        aria-modal="true"
        aria-label={paper.title}
        onClick={(event) => event.stopPropagation()}
      >
        {/* the PDF is a frame: Tab out of it is the browser's, and these turn it round (focus.ts) */}
        <TabEdge box={panel} />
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
        {(paper.text_problems ?? []).length > 0 && (
          <section className="text-problems" aria-label="Text problems">
            <p>
              <strong>The text of this PDF could not be read well.</strong> The agents screen and answer from that text,
              and quotes are checked against it, so check this paper's decisions and answers yourself.
            </p>
            <ul>
              {(paper.text_problems ?? []).map((problem, i) => (
                <li key={i}>{problem}</li>
              ))}
            </ul>
          </section>
        )}
        {(paper.ocr_pages ?? []).length > 0 && (
          <section className="text-problems" aria-label="Text recognition">
            <p>
              <strong>
                {paper.ocr_pages!.length === paper.pages
                  ? "Every page of this PDF is a scan"
                  : `${pageList(paper.ocr_pages!)} of this PDF ${paper.ocr_pages!.length === 1 ? "is a scan" : "are scans"}`}
                , read by text recognition (OCR).
              </strong>{" "}
              That text can differ from the page by a character or a word, so check quotes from{" "}
              {paper.ocr_pages!.length === 1 ? "that page" : "those pages"} against the PDF.
            </p>
          </section>
        )}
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
                  // Tab goes into the PDF. A new page replaces the frame, so the browser's own move
                  // would land on a frame that is gone: change the page first, then give the new
                  // frame focus (#813).
                  if (e.key === "Tab" && !e.shiftKey && tab === "pdf" && pageOf(pageText) !== page) {
                    e.preventDefault();
                    toFrame.current = true;
                    goTo(pageText);
                  }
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
        {/* on the Text and Details tabs the body scrolls and may hold no control: a stop of its own,
            so the keyboard can reach it and scroll */}
        <div
          className="viewer-body"
          {...(tab === "pdf" ? {} : { tabIndex: 0, role: "region", "aria-label": `${tab === "text" ? "Text" : "Details"} of ${paper.title}` })}
        >
          {tab === "pdf" && (
            <iframe
              ref={frame}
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
              <AbstractSection
                slug={slug}
                paper={paper}
                person={inLibrary ? person : undefined}
                loadFailed={error !== null}
                draft={draft}
                setDraft={setDraft}
                onSaved={(saved) => {
                  setPaper((now) => ({ ...now, ...saved }));
                  window.dispatchEvent(new Event(PAPER_CHANGED));
                }}
              />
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
        <TabEdge box={panel} end />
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

/** The abstract, and (for a paper in the library, with a person named) a box to type it in. */
function AbstractSection({
  slug,
  paper,
  person,
  loadFailed,
  draft,
  setDraft,
  onSaved,
}: {
  slug: string;
  paper: Paper;
  person: string | undefined;
  loadFailed: boolean;
  draft: string | null;
  setDraft: (draft: string | null) => void;
  onSaved: (paper: Paper) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abstract = paper.abstract?.trim() ?? "";
  const canEdit = person !== undefined;
  const named = useCanAct(person ?? ""); // a name, and a role that may write (H12-2b)
  const held = useContext(Held); // a running job: the server refuses the save until it ends
  const refused = useContext(Refused);
  // a library row says only that there is an abstract; its text comes with the whole record
  const unloaded = !abstract && paper.has_abstract === true;

  async function save(text: string) {
    setSaving(true);
    setError(null);
    try {
      onSaved(await api.setAbstract(slug, (person ?? "").trim(), paper.id, text));
      setDraft(null);
    } catch (err) {
      setError((err as Error).message);
      refused(err);
    } finally {
      setSaving(false);
    }
  }

  if (draft !== null) {
    return (
      <form
        className="abstract-edit"
        onSubmit={(e) => {
          e.preventDefault();
          void save(draft);
        }}
      >
        <label htmlFor="abstract-text">
          <h3>Abstract</h3>
        </label>
        <p className="hint">Paste it from the paper or the publisher's page. It is saved with your name.</p>
        <textarea id="abstract-text" rows={9} value={draft} autoFocus onChange={(e) => setDraft(e.target.value)} />
        {!named && <p className="hint">{cannot("save")}</p>}
        {named && held && <p className="hint">{held} You can save once it has finished.</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="edit-actions">
          <button
            type="button"
            className="secondary small"
            onClick={() => {
              setDraft(null);
              setError(null);
            }}
          >
            Cancel
          </button>
          <button type="submit" className="small" disabled={!named || held !== null || saving || draft.trim() === ""}>
            Save the abstract
          </button>
        </div>
      </form>
    );
  }

  return (
    <div className="abstract-show">
      <div className="abstract-head">
        <h3>Abstract</h3>
        {canEdit && abstract && (
          <button type="button" className="link" onClick={() => setDraft(abstract)}>
            Edit
          </button>
        )}
      </div>
      {abstract ? (
        <p>{abstract}</p>
      ) : unloaded ? (
        <p className="hint">{loadFailed ? "The abstract could not be loaded." : "Loading the abstract…"}</p>
      ) : canEdit ? (
        <div className="abstract-missing">
          <p>
            No abstract came with this paper. The filter agent screens on the title and the abstract, so adding it helps
            it decide.
          </p>
          <button type="button" className="secondary small" onClick={() => setDraft("")}>
            Add the abstract
          </button>
        </div>
      ) : (
        <p>The database gave no abstract.</p>
      )}
    </div>
  );
}

/** "Page 3", "Pages 2, 3 and 7", runs joined: "Pages 1–12 and 14". */
export function pageList(pages: number[]): string {
  const runs: string[] = [];
  const sorted = [...pages].sort((a, b) => a - b);
  for (let i = 0; i < sorted.length; i++) {
    let end = i;
    while (end + 1 < sorted.length && sorted[end + 1] === sorted[end] + 1) end++;
    runs.push(end > i + 1 ? `${sorted[i]}–${sorted[end]}` : String(sorted[i]));
    if (end > i + 1) i = end;
  }
  const last = runs.pop();
  const list = runs.length ? `${runs.join(", ")} and ${last}` : last;
  return `${sorted.length === 1 ? "Page" : "Pages"} ${list}`;
}
