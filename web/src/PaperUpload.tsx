// The person's own PDFs in the paper library (SPEC §3.8). Uploading works from the start of a
// review, not only at Gather's Upload step: the Project and Scoping pages show this card, and the
// Gather page shows it beside the steps. Each file is uploaded and ingested on its own request.
import { useContext, useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { useVisibleRows } from "./components/visibleRows";
import { api, PAPER_CHANGED, type Paper, type UploadResult } from "./api";
import PaperViewer, { origin } from "./PaperViewer";
import { Held, useCanAct, cannot } from "./access";

type Item = UploadResult["items"][number];

interface UploadProps {
  slug: string;
  person: string;
  /** Something changed on the server: reload what shows the library. */
  onChanged: () => void;
  setError: (message: string | null) => void;
}

type UploadHookProps = UploadProps & { onDone: (items: Item[]) => void };

/** Upload PDFs one at a time; ``progress`` says which one is going, ``onDone`` gets what became of each.
 * One request per file, but only the last submits the upload step, so a batch reopens and submits it
 * once (#232); if the last one fails after others went in, the library is submitted on its own. */
function useUpload({ slug, person, onChanged, setError, onDone }: UploadHookProps) {
  const [progress, setProgress] = useState<string | null>(null);
  async function upload(files: File[]) {
    setError(null);
    const done: Item[] = [];
    try {
      let submitted = false;
      for (const [index, file] of files.entries()) {
        setProgress(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        const last = index === files.length - 1;
        try {
          const part = files.length === 1 ? "alone" : last ? "last" : "open";
          const result = await api.upload(slug, file, person.trim(), part);
          done.push(...result.items);
          submitted = last;
        } catch (err) {
          done.push({ file: file.name, ok: false, paper_id: null, title: null, duplicate: false, error: (err as Error).message });
        }
      }
      // the last request failed (a network error, a refusal): the project's own status says whether
      // an earlier one left the upload step drafting with papers in the library (an answer may have
      // been lost on the way). Only then is it submitted, as each request used to: an upload made at
      // another step (the Project page, the search) touched no step.
      if (!submitted && files.length > 1) {
        try {
          const now = await api.status(slug);
          if (now.checkpoint === "gather.upload" && now.status === "drafting" && now.papers > 0) {
            await api.submitLibrary(slug, person.trim());
          }
        } catch (err) {
          setError((err as Error).message);
        }
      }
    } finally {
      setProgress(null);
      onDone(done);
      onChanged();
    }
  }
  return { progress, upload };
}

/** Choose PDFs and upload them one at a time; ``onDone`` gets what became of each. */
export function UploadControl(props: UploadHookProps) {
  const { progress, upload } = useUpload(props);
  return <UploadButton person={props.person} progress={progress} upload={upload} />;
}

function UploadButton({ person, progress, upload }: { person: string; progress: string | null; upload: (files: File[]) => Promise<void> }) {
  const input = useRef<HTMLInputElement>(null);
  const named = useCanAct(person);
  const held = useContext(Held);
  return (
    <>
      <label
        className={`add-pdfs${named && held === null && progress === null ? "" : " disabled"}`}
        title={named ? (held ?? undefined) : cannot("upload")}
      >
        <input
          ref={input}
          type="file"
          accept="application/pdf,.pdf"
          multiple
          aria-label="PDF files"
          disabled={!named || held !== null || progress !== null}
          onChange={(e) => {
            const files = [...(e.target.files ?? [])];
            if (files.length > 0)
              void upload(files).finally(() => {
                if (input.current) input.current.value = "";
              });
          }}
        />
        <span aria-hidden="true">＋</span> Add PDFs
      </label>
      {progress && <Working text={progress} />}
    </>
  );
}

/** One line for an upload: "2 added · 1 already in the library · 1 failed". */
function UploadSummary({ items }: { items: Item[] }) {
  const added = items.filter((i) => i.ok && !i.duplicate).length;
  const already = items.filter((i) => i.duplicate).length;
  const failed = items.filter((i) => !i.ok);
  const parts = [
    added > 0 && `${added} added`,
    already > 0 && `${already} already in the library`,
    failed.length > 0 && `${failed.length} failed`,
  ].filter(Boolean);
  return (
    <div className="upload-summary">
      <p role="status">{parts.join(" · ")}</p>
      {failed.length > 0 && (
        <ul aria-label="Upload problems">
          {failed.map((item) => (
            <li key={item.file}>
              <strong>{item.file}</strong>: {item.error}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The card on the Project and Scoping pages: add papers before Gather. */
export default function PaperUpload({ slug, person, papers, onChanged }: Omit<UploadProps, "setError"> & { papers: number }) {
  const [viewing, setViewing] = useState<Paper | null>(null);
  return (
    <>
      <LibraryPanel
        title="Your papers"
        className="paper-upload"
        slug={slug}
        person={person}
        papers={papers}
        canUpload
        onChanged={onChanged}
        onOpen={(paper) => setViewing(paper)}
      >
        <p className="quiet">
          Add the PDFs you already have to the library now, or during Gather. They are the seed papers the searches
          are checked against, and the agents can read them.
        </p>
      </LibraryPanel>
      {viewing && (
        <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} person={person} />
      )}
    </>
  );
}

interface PanelProps extends Omit<UploadProps, "setError"> {
  title: string;
  className?: string;
  /** How many papers the library holds (from the project status): the list reloads when it changes. */
  papers: number;
  /** Whether papers can still be added here (until Gather ends). */
  canUpload: boolean;
  onOpen: OpenPaper;
  children?: ReactNode;
}

/** From this many papers, a find box filters the list. */
const FIND_FROM = 7;

/** The library's papers, reloaded whenever ``count`` (the project's paper count) changes. */
function useLibrary(slug: string, count: number) {
  const [papers, setPapers] = useState<Paper[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // a record changed in the viewer (an abstract typed in): read the list again
  const [changes, setChanges] = useState(0);
  useEffect(() => {
    const changed = () => setChanges((n) => n + 1);
    window.addEventListener(PAPER_CHANGED, changed);
    return () => window.removeEventListener(PAPER_CHANGED, changed);
  }, []);
  useEffect(() => {
    let current = true;
    api
      .papers(slug)
      .then((loaded) => {
        if (!current) return;
        setPapers(Array.isArray(loaded.papers) ? loaded.papers : []);
        setLoadError(null);
      })
      .catch((err: Error) => {
        if (current) setLoadError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, count, changes]);
  return { papers, loadError };
}

/** The library with the upload control on top: papers grouped by where they came from, one compact
 * row each (the title clamped, the full title on hover), each opening the viewer. */
export function LibraryPanel({ title, className, slug, person, papers: count, canUpload, onChanged, onOpen, children }: PanelProps) {
  const { papers, loadError } = useLibrary(slug, count);
  const [error, setError] = useState<string | null>(null);
  // the last upload's summary and New marks stay until the next upload, on purpose
  const [uploaded, setUploaded] = useState<Item[]>([]);
  const [find, setFind] = useState("");
  const id = useId();
  const fresh = new Set(uploaded.filter((i) => i.ok && !i.duplicate).map((i) => i.paper_id));
  // the find box shows from FIND_FROM papers; below that a stale filter is ignored
  const needle = papers !== null && papers.length >= FIND_FROM ? find.trim().toLowerCase() : "";
  const shown = (papers ?? []).filter((p) => !needle || (p.title || p.id).toLowerCase().includes(needle));
  const groups = new Map<string, Paper[]>();
  for (const paper of shown) {
    const from = origin(paper) ?? "Other";
    groups.set(from, [...(groups.get(from) ?? []), paper]);
  }
  return (
    <section className={`library-panel${className ? ` ${className}` : ""}`} aria-labelledby={id}>
      <h2 id={id}>
        {title} <span className="count">{count} {count === 1 ? "paper" : "papers"}</span>
      </h2>
      {children}
      {canUpload && (
        <UploadControl slug={slug} person={person} onChanged={onChanged} setError={setError} onDone={setUploaded} />
      )}
      {uploaded.length > 0 && <UploadSummary items={uploaded} />}
      {error && <p className="error">{error}</p>}
      {loadError && <p className="error">{loadError}</p>}
      {papers !== null && papers.length >= FIND_FROM && (
        <input
          type="search"
          className="library-find"
          aria-label="Find in the library"
          placeholder="Find a paper"
          value={find}
          onChange={(e) => setFind(e.target.value)}
        />
      )}
      {papers === null ? (
        !loadError && <p className="quiet">Loading…</p>
      ) : papers.length === 0 ? (
        <p className="quiet">No papers in the library yet.</p>
      ) : shown.length === 0 ? (
        <p className="quiet">No title matches.</p>
      ) : (
        <div className="library-list" aria-label="Papers in the library" role="group">
          {[...groups].map(([from, group]) => (
            <section key={from} className="library-group" aria-label={`${from}: ${group.length}`}>
              <h3>
                {from} <span>{group.length}</span>
              </h3>
              <ul>
                {group.map((paper) => (
                  <li key={paper.id}>
                    <button
                      type="button"
                      className="paper-row"
                      title={paper.title || paper.id}
                      aria-label={[
                        paper.title || paper.id,
                        fresh.has(paper.id) ? "new" : null,
                        paper.year,
                        paper.has_pdf ? "PDF" : null,
                      ]
                        .filter((part) => part != null)
                        .join(", ")}
                      onClick={() => onOpen(paper, true)}
                    >
                      <span className="paper-title">{paper.title || paper.id}</span>
                      <span className="paper-meta">
                        {fresh.has(paper.id) && <span className="new">New</span>}
                        {paper.year ?? ""}
                        {paper.has_pdf && <span className="pdf">PDF</span>}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </section>
  );
}

type SortKey = "title" | "year" | "pages";

const isPdf = (file: File) => file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");

interface WorkspaceProps extends Omit<UploadProps, "setError"> {
  /** How many papers the library holds (from the project status): the list reloads when it changes. */
  papers: number;
  /** Whether papers can still be added here (until Gather ends). */
  canUpload: boolean;
  onOpen: OpenPaper;
}

/**
 * The library as the whole Gather page, for when papers come in by upload only (H2-16): totals, a
 * find box and Add PDFs on top, PDFs dropped anywhere on it are uploaded, and one table row per paper
 * (title, year, pages, whether its text was read), each opening the viewer.
 */
export function LibraryWorkspace({ slug, person, papers: count, canUpload, onChanged, onOpen }: WorkspaceProps) {
  const { papers, loadError } = useLibrary(slug, count);
  const [error, setError] = useState<string | null>(null);
  const [uploaded, setUploaded] = useState<Item[]>([]);
  const [find, setFind] = useState("");
  const [onlyMissing, setOnlyMissing] = useState(false);
  const [sort, setSort] = useState<{ key: SortKey; up: boolean }>({ key: "title", up: true });
  const [dragging, setDragging] = useState(false);
  const { progress, upload } = useUpload({ slug, person, onChanged, setError, onDone: setUploaded });
  const id = useId();
  const named = useCanAct(person);
  const droppable = canUpload && named && progress === null;

  const all = papers ?? [];
  const fresh = new Set(uploaded.filter((i) => i.ok && !i.duplicate).map((i) => i.paper_id));
  const needle = find.trim().toLowerCase();
  const noAbstract = all.filter((p) => p.has_abstract === false).length;
  // the filter's button is shown only while a paper lacks an abstract: once the last one is filled
  // in, the filter is off too, or the library would be empty with nothing to undo it
  const missingOnly = onlyMissing && noAbstract > 0;
  const shown = all
    .filter((p) => !needle || (p.title || p.id).toLowerCase().includes(needle))
    .filter((p) => !missingOnly || p.has_abstract === false)
    .sort((a, b) => {
      const sign = sort.up ? 1 : -1;
      if (sort.key === "title") return sign * (a.title || a.id).localeCompare(b.title || b.id);
      const x = (sort.key === "year" ? a.year : a.pages) ?? null;
      const y = (sort.key === "year" ? b.year : b.pages) ?? null;
      if (x === y) return (a.title || a.id).localeCompare(b.title || b.id);
      if (x === null) return 1; // unknown values last, whichever the direction
      if (y === null) return -1;
      return sign * (x - y);
    });
  // a library of thousands of papers draws only the rows near the view (H14-3b); the paper last
  // opened stays drawn, so focus can go back to its title when the viewer closes
  const [opened, setOpened] = useState<string | null>(null);
  const { ref: rowsRef, pieces } = useVisibleRows(shown.length, { rowHeight: 41, keep: shown.findIndex((p) => p.id === opened) });
  const pages = all.filter((p) => p.has_text !== false).reduce((sum, p) => sum + (p.pages ?? 0), 0); // read pages only
  const years = all.map((p) => p.year).filter((y): y is number => typeof y === "number");
  const span = years.length === 0 ? null : Math.min(...years) === Math.max(...years) ? `${years[0]}` : `${Math.min(...years)}–${Math.max(...years)}`;
  const unread = all.filter((p) => p.has_pdf && p.has_text === false).length;

  function header(key: SortKey, label: string, className?: string) {
    const active = sort.key === key;
    return (
      <th scope="col" className={className} aria-sort={active ? (sort.up ? "ascending" : "descending") : "none"}>
        <button type="button" className="sort" onClick={() => setSort({ key, up: active ? !sort.up : key === "title" })}>
          {label}
          <span aria-hidden="true">{active ? (sort.up ? " ↑" : " ↓") : ""}</span>
        </button>
      </th>
    );
  }

  return (
    <section
      className={`library-workspace${dragging ? " dropping" : ""}`}
      aria-labelledby={id}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        // a file dropped here never opens in the tab in place of the app; a refused drop still
        // arrives (no dropEffect "none", which would cancel it), so the drop can say why
        e.preventDefault();
        if (droppable) setDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(false);
        if (!droppable) {
          setError(
            !canUpload
              ? "The library takes no more uploads: the review has moved past Gather."
              : !named
                ? cannot("upload")
                : "Wait for the upload to finish, then drop more.",
          );
          return;
        }
        const files = [...e.dataTransfer.files];
        const pdfs = files.filter(isPdf);
        if (pdfs.length > 0) void upload(pdfs); // clears the last message first
        const left = files.length - pdfs.length;
        if (left > 0) setError(`${left} of the dropped ${left === 1 ? "files is not a PDF and was" : "files are not PDFs and were"} left out.`);
      }}
    >
      <div className="workspace-head">
        <div>
          <h2 id={id}>Your library</h2>
          <p className="workspace-stats">
            <strong>{count}</strong> {count === 1 ? "paper" : "papers"}
            {pages > 0 && (
              <>
                {" · "}
                <strong>{pages.toLocaleString()}</strong> pages read
              </>
            )}
            {span && <> · {span}</>}
            {unread > 0 && (
              <>
                {" · "}
                <span className="warn">{unread} without text</span>
              </>
            )}
            {noAbstract > 0 && (
              <>
                {" · "}
                <button
                  type="button"
                  className="link warn"
                  aria-pressed={onlyMissing}
                  title={onlyMissing ? "Show every paper" : "Show only the papers without an abstract"}
                  onClick={() => setOnlyMissing((on) => !on)}
                >
                  {noAbstract} without an abstract
                </button>
              </>
            )}
          </p>
        </div>
        <div className="workspace-tools">
          {all.length > 0 && (
            <input
              type="search"
              className="library-find"
              aria-label="Find in the library"
              placeholder="Find a paper"
              value={find}
              onChange={(e) => setFind(e.target.value)}
            />
          )}
          {canUpload && <UploadButton person={person} progress={progress} upload={upload} />}
        </div>
      </div>
      {progress && <Working text={progress} />}
      {uploaded.length > 0 && <UploadSummary items={uploaded} />}
      {error && <p className="error">{error}</p>}
      {loadError && <p className="error">{loadError}</p>}
      {papers === null ? (
        !loadError && <p className="quiet">Loading…</p>
      ) : papers.length === 0 ? (
        <div className="drop-empty">
          <p>
            <strong>No papers yet.</strong>
          </p>
          <p className="quiet">
            {canUpload
              ? named
                ? "Drop your PDFs here, or use Add PDFs. Each one is read page by page, so answers can cite pages later."
                : cannot("add papers")
              : "No papers were added to this review."}
          </p>
        </div>
      ) : shown.length === 0 ? (
        <p className="quiet">No title matches.</p>
      ) : (
        <div className="workspace-table">
          <table className="data library-table" aria-rowcount={shown.length + 1}>
            <thead>
              <tr aria-rowindex={1}>
                {header("title", "Title")}
                {header("year", "Year", "num")}
                {header("pages", "Pages", "num")}
                <th scope="col">Text</th>
              </tr>
            </thead>
            <tbody ref={rowsRef as RefObject<HTMLTableSectionElement>}>
              {pieces.map((piece) => {
                if (!("row" in piece)) {
                  return (
                    <tr key={piece.key} data-spacer="true" aria-hidden="true">
                      <td colSpan={4} style={{ height: piece.room, padding: 0, border: 0 }} />
                    </tr>
                  );
                }
                const paper = shown[piece.row];
                return (
                  // the rows not drawn still count, for a screen reader: row N of the whole list
                  <tr key={paper.id} aria-rowindex={piece.row + 2}>
                    <td>
                      <button
                        type="button"
                        className="link paper-link"
                        title={paper.title || paper.id}
                        onClick={() => {
                          setOpened(paper.id);
                          onOpen(paper, true);
                        }}
                      >
                        {paper.title || paper.id}
                      </button>
                      {fresh.has(paper.id) && <span className="new">New</span>}
                      {paper.has_abstract === false && <span className="no-abstract">No abstract</span>}
                    </td>
                    <td className="num">{paper.year ?? "—"}</td>
                    <td className="num">{paper.pages ?? "—"}</td>
                    <td>
                      {!paper.has_pdf ? (
                        <span className="quiet">No PDF</span>
                      ) : paper.has_text === false ? (
                        <span className="warn">Not read</span>
                      ) : (paper.text_problems ?? []).length > 0 ? (
                        // the reasons are in the paper's viewer, which the title opens
                        <span className="warn" title={(paper.text_problems ?? []).join(" ")}>
                          Read poorly
                        </span>
                      ) : (paper.ocr_pages ?? []).length > 0 ? (
                        <span className="ok" title="Some or all pages are scans, read by text recognition (OCR).">
                          Read by OCR
                        </span>
                      ) : (
                        <span className="ok">Read</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {droppable && all.length > 0 && <p className="drop-hint">Drop more PDFs anywhere on the library to add them.</p>}
      {dragging && (
        <div className="drop-overlay" aria-hidden="true">
          Drop the PDFs to add them
        </div>
      )}
    </section>
  );
}

export type OpenPaper = (paper: Paper, inLibrary: boolean) => void;

export function PaperLink({ paper, onOpen }: { paper: Paper; onOpen: () => void }) {
  return (
    <button type="button" className="link paper-link" onClick={onOpen}>
      {paper.title || paper.id}
    </button>
  );
}

export function Working({ text }: { text: string }) {
  return (
    <p className="working" role="status">
      <span className="spinner" aria-hidden="true" /> {text}
    </p>
  );
}
