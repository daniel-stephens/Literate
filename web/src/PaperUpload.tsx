// The person's own PDFs in the paper library (SPEC §3.8). Uploading works from the start of a
// review, not only at Gather's Upload step: the Project and Scoping pages show this card, and the
// Gather page shows it beside the steps. Each file is uploaded and ingested on its own request.
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api, type Paper, type UploadResult } from "./api";
import PaperViewer, { origin } from "./PaperViewer";

type Item = UploadResult["items"][number];

interface UploadProps {
  slug: string;
  person: string;
  /** Something changed on the server: reload what shows the library. */
  onChanged: () => void;
  setError: (message: string | null) => void;
}

/** Choose PDFs and upload them one at a time; ``onDone`` gets what became of each. */
export function UploadControl({ slug, person, onChanged, setError, onDone }: UploadProps & { onDone: (items: Item[]) => void }) {
  const [progress, setProgress] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const named = person.trim() !== "";

  async function upload(files: File[]) {
    setError(null);
    const done: Item[] = [];
    try {
      for (const [index, file] of files.entries()) {
        setProgress(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        try {
          const result = await api.upload(slug, file, person.trim());
          done.push(...result.items);
        } catch (err) {
          done.push({ file: file.name, ok: false, paper_id: null, title: null, duplicate: false, error: (err as Error).message });
        }
      }
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
      onDone(done);
      onChanged();
    }
  }

  return (
    <>
      <label className={`add-pdfs${named && progress === null ? "" : " disabled"}`}>
        <input
          ref={input}
          type="file"
          accept="application/pdf,.pdf"
          multiple
          aria-label="PDF files"
          disabled={!named || progress !== null}
          onChange={(e) => {
            const files = [...(e.target.files ?? [])];
            if (files.length > 0) void upload(files);
          }}
        />
        <span aria-hidden="true">＋</span> {named ? "Add PDFs" : "Enter your name above to upload"}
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
        <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} />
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

/** The library with the upload control on top: papers grouped by where they came from, one compact
 * row each (the title clamped, the full title on hover), each opening the viewer. */
export function LibraryPanel({ title, className, slug, person, papers: count, canUpload, onChanged, onOpen, children }: PanelProps) {
  const [papers, setPapers] = useState<Paper[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // the last upload's summary and New marks stay until the next upload, on purpose
  const [uploaded, setUploaded] = useState<Item[]>([]);
  const [find, setFind] = useState("");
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
  }, [slug, count]);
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
