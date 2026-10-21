// The person's own PDFs in the paper library (SPEC §3.8). Uploading works from the start of a
// review, not only at Gather's Upload step: the Project and Scoping pages show this card, and the
// Upload step uses the same control. Each file is uploaded and ingested on its own request.
import { useEffect, useRef, useState, type ReactNode } from "react";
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

/** Choose PDFs, upload them one at a time, and say what became of each. */
export function UploadControl({ slug, person, onChanged, setError }: UploadProps) {
  const [progress, setProgress] = useState<string | null>(null);
  const [results, setResults] = useState<Item[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const named = person.trim() !== "";

  async function upload(files: File[]) {
    setError(null);
    setResults([]);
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
        setResults([...done]);
      }
    } finally {
      setProgress(null);
      if (input.current) input.current.value = "";
      onChanged();
    }
  }

  return (
    <>
      <label className={`file-drop${named && progress === null ? "" : " disabled"}`}>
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
        <span>{named ? "Choose PDFs to upload" : "Enter your name above to upload"}</span>
      </label>
      {progress && <Working text={progress} />}
      {results.length > 0 && (
        <ul className="upload-results" aria-label="Upload results">
          {results.map((item) => (
            <li key={item.file} className={item.ok ? "ok" : "failed"}>
              <span aria-hidden="true">{item.ok ? "✓" : "✗"}</span> {item.file}
              {item.ok
                ? item.duplicate
                  ? ` · already in the library as ${item.paper_id}`
                  : ` · ${item.title ?? item.paper_id}`
                : ` · ${item.error}`}
            </li>
          ))}
        </ul>
      )}
    </>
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

/** The library with the upload control on top: every paper, where it came from, each opening the viewer. */
export function LibraryPanel({ title, className, slug, person, papers: count, canUpload, onChanged, onOpen, children }: PanelProps) {
  const [papers, setPapers] = useState<Paper[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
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
  const id = `${className ?? "library"}-title`;
  return (
    <section className={`library-panel${className ? ` ${className}` : ""}`} aria-labelledby={id}>
      <h2 id={id}>
        {title} <span className="count">{count} {count === 1 ? "paper" : "papers"}</span>
      </h2>
      {children}
      {canUpload && <UploadControl slug={slug} person={person} onChanged={onChanged} setError={setError} />}
      {error && <p className="error">{error}</p>}
      {loadError && <p className="error">{loadError}</p>}
      {papers === null ? (
        !loadError && <p className="quiet">Loading…</p>
      ) : papers.length === 0 ? (
        <p className="quiet">No papers in the library yet.</p>
      ) : (
        <ul className="library-list" aria-label="Papers in the library">
          {papers.map((paper) => (
            <li key={paper.id}>
              <PaperLink paper={paper} onOpen={() => onOpen(paper, true)} />
              <span className="meta">
                {[paper.year, origin(paper), paper.has_pdf ? "PDF" : null].filter((part) => part != null).join(" · ")}
              </span>
            </li>
          ))}
        </ul>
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
