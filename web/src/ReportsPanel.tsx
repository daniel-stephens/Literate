// The review's outputs (SPEC §3.8 synthesis output, H5-7): the PRISMA counts and diagram, the
// references, the library, screening and charting tables, the search-strategy appendix (H4-7), and
// the latest synthesis report, each a download, and each viewable first in a preview. "Export now" writes the export files from the review
// as it stands; it never moves a stage.
import { useEffect, useRef, useState } from "react";
import { api, type ReportFile } from "./api";
import FileView from "./FileViews";

export { parseCsv } from "./fileReaders";

interface Props {
  slug: string;
  /** Bumped when the project changes, so the list reloads. */
  revision: number;
}

const ABOUT: Record<string, string> = {
  "prisma.json": "PRISMA flow counts (JSON)",
  "prisma.md": "PRISMA flow diagram (Mermaid)",
  "references.bib": "References (BibTeX)",
  "papers.csv": "The library (CSV)",
  "screening.csv": "Screening record: every paper's decision and why (CSV)",
  "charting.csv": "Charting table: each included paper's answers with quotes (CSV)",
  "search_strategy.md": "Search strategy appendix: every query, database, date and count (Markdown)",
  "search_strategy.csv": "Search strategy appendix as a table, one row per search (CSV)",
  "prisma_scr_checklist.md": "PRISMA-ScR checklist: what the project recorded for each item, and what is left to write (Markdown)",
  "prisma_scr_checklist.csv": "PRISMA-ScR checklist as a table (CSV)",
  "report.md": "Synthesis report (Markdown)",
};

/** A list of the review's report files with a download link each, and an Export now button. */
export default function ReportsPanel({ slug, revision }: Props) {
  const [files, setFiles] = useState<ReportFile[] | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loads, setLoads] = useState(0);
  const [viewing, setViewing] = useState<ReportFile | null>(null);

  useEffect(() => {
    let current = true;
    api
      .reports(slug)
      .then((loaded) => {
        if (!current) return;
        setFiles(loaded.files);
        setVersion(loaded.report_version);
      })
      .catch((err: Error) => current && setError(err.message));
    return () => {
      current = false;
    };
  }, [slug, revision, loads]);

  async function exportNow() {
    setBusy(true);
    setError(null);
    try {
      await api.exportAll(slug);
      setLoads((n) => n + 1);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="reports" aria-label="Downloads">
      <div className="reports-head">
        <h2>Downloads</h2>
        <button type="button" disabled={busy} onClick={() => void exportNow()}>
          {busy ? "Exporting…" : "Export now"}
        </button>
      </div>
      <p className="hint">
        Export writes the files from the review as it stands; signing off the synthesis writes them too.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {files && (
        <>
          {written(files).length > 0 && (
            <FileList slug={slug} files={written(files)} version={version} onView={setViewing} />
          )}
          {unwritten(files).length > 0 && (
            <details className="report-missing">
              <summary>
                {unwritten(files).length === 1 ? "1 file not written yet" : `${unwritten(files).length} files not written yet`}
                {": Export now writes them; the report is written when the synthesis agent runs."}
              </summary>
              <FileList slug={slug} files={unwritten(files)} version={version} onView={setViewing} />
            </details>
          )}
        </>
      )}
      {viewing && <FilePreview key={viewing.name} slug={slug} file={viewing} onClose={() => setViewing(null)} />}
    </section>
  );
}

const written = (files: ReportFile[]) => files.filter((f) => f.exists);
const unwritten = (files: ReportFile[]) => files.filter((f) => !f.exists);

function FileList({
  slug,
  files,
  version,
  onView,
}: {
  slug: string;
  files: ReportFile[];
  version: number | null;
  onView: (file: ReportFile) => void;
}) {
  return (
    <ul className="report-files">
      {files.map((file) => (
        <li key={file.name}>
          {file.exists ? (
            <button type="button" className="link file-name" title={`View ${file.name}`} onClick={() => onView(file)}>
              {file.name}
            </button>
          ) : (
            <span className="missing">{file.name}</span>
          )}
          <span className="about">
            {ABOUT[file.name] ?? file.name}
            {file.name === "report.md" && version !== null ? ` · v${version}` : ""}
          </span>
          <span className="when">{file.exists ? writtenAt(file) : "not written yet"}</span>
          <span className="report-file-actions">
            {file.exists && (
              <>
                <button type="button" className="secondary small" aria-label={`View ${file.name}`} onClick={() => onView(file)}>
                  View
                </button>
                <a
                  className="button secondary small"
                  href={api.reportUrl(slug, file.name)}
                  download
                  aria-label={`Download ${file.name}`}
                >
                  Download
                </a>
              </>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

function writtenAt(file: ReportFile): string {
  const when = file.modified ? new Date(file.modified).toLocaleString() : "";
  const size = file.bytes === null ? "" : file.bytes < 1024 ? `${file.bytes} B` : `${Math.round(file.bytes / 1024)} KB`;
  return [when, size].filter(Boolean).join(" · ");
}

/** A report file shown in a dialog before it is downloaded, drawn as what it is (FileViews). */
function FilePreview({ slug, file, onClose }: { slug: string; file: ReportFile; onClose: () => void }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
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
    let current = true;
    fetch(api.reportUrl(slug, file.name))
      .then(async (response) => {
        if (!response.ok) throw new Error(`${file.name} could not be read (${response.status})`);
        return response.text();
      })
      .then((loaded) => current && setText(loaded))
      .catch((err: Error) => current && setError(err.message));
    return () => {
      current = false;
    };
  }, [slug, file.name]);

  let body: React.ReactNode = <p className="hint">Reading {file.name}…</p>;
  if (error) {
    body = (
      <p className="error" role="alert">
        {error}
      </p>
    );
  } else if (text !== null) {
    body = <FileView name={file.name} text={text} />;
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal file-preview"
        role="dialog"
        aria-modal="true"
        aria-labelledby="file-preview-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="file-preview-head">
          <div>
            <h2 id="file-preview-title">{file.name}</h2>
            <p className="hint">{ABOUT[file.name] ?? file.name}</p>
          </div>
          <div className="modal-actions">
            <a className="button" href={api.reportUrl(slug, file.name)} download>
              Download
            </a>
            <button ref={close} type="button" className="secondary" onClick={onClose}>
              Close
            </button>
          </div>
        </div>
        <div className="file-preview-body">{body}</div>
      </div>
    </div>
  );
}
