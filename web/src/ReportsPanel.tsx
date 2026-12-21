// The review's outputs (SPEC §3.8 synthesis output, H5-7): the PRISMA counts and diagram, the
// references, the library, screening and charting tables, the search-strategy appendix (H4-7), and
// the latest synthesis report, each a download. Each written file but the zip also opens on the page
// (View, H5-18). "Export now" writes the export files from the review as it stands; it never moves a
// stage.
import { useEffect, useState } from "react";
import { api, type ReportFile } from "./api";
import FileView from "./FileView";
import { fileKind } from "./fileFormats";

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
  "appraisal.csv": "Appraisal table: one row per study and criterion, with the judgement, its reason and quote, and who made it (CSV)",
  "fulltext_excluded.csv": "Full-text exclusions: each report excluded at full text and its one reason (CSV)",
  "prisma_scr_checklist.md": "PRISMA-ScR checklist: what the project recorded for each item, and what is left to write (Markdown)",
  "prisma_scr_checklist.csv": "PRISMA-ScR checklist as a table (CSV)",
  "methods.md": "Methods section generated from the log: who decided what, agreement, models and cost; every number links to its source (Markdown)",
  "availability.zip": "Data bundle (PRISMA 2020 item 27): protocol versions, decisions, searches, answers, appraisals and reports, with a SHA-256 manifest (zip)",
  "prisma_2020_checklist.md": "PRISMA 2020 checklist: what the project recorded for each item and sub-item, and what is left to write (Markdown)",
  "prisma_2020_checklist.csv": "PRISMA 2020 checklist as a table (CSV)",
  "report.md": "Synthesis report (Markdown)",
};

/** A list of the review's report files with a download link each, and an Export now button. */
export default function ReportsPanel({ slug, revision }: Props) {
  const [files, setFiles] = useState<ReportFile[] | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loads, setLoads] = useState(0);
  /** The file open in the viewer, by name. */
  const [viewing, setViewing] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    api
      .reports(slug)
      .then((loaded) => {
        if (!current) return;
        setFiles(loaded.files);
        // a file that is no longer written (or no longer listed) closes, and stays closed if it is
        // written again
        setViewing((name) => (loaded.files.some((f) => f.name === name && f.exists) ? name : null));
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

  const open = files?.find((f) => f.name === viewing && f.exists) ?? null;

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
            <FileList
              slug={slug}
              files={written(files)}
              version={version}
              viewing={viewing}
              onView={(name) => setViewing(viewing === name ? null : name)}
            />
          )}
          {open && (
            <FileView
              key={`${open.name} ${open.modified ?? ""}`}
              slug={slug}
              name={open.name}
              onClose={() => setViewing(null)}
            />
          )}
          {unwritten(files).length > 0 && (
            <details className="report-missing">
              <summary>
                {unwritten(files).length === 1 ? "1 file not written yet" : `${unwritten(files).length} files not written yet`}
                {": Export now writes them; the report is written when the synthesis agent runs."}
              </summary>
              <FileList slug={slug} files={unwritten(files)} version={version} />
            </details>
          )}
        </>
      )}
    </section>
  );
}

const written = (files: ReportFile[]) => files.filter((f) => f.exists);
const unwritten = (files: ReportFile[]) => files.filter((f) => !f.exists);

interface ListProps {
  slug: string;
  files: ReportFile[];
  version: number | null;
  /** Written files only: the one open in the viewer, and how to open or close one. */
  viewing?: string | null;
  onView?: (name: string) => void;
}

function FileList({ slug, files, version, viewing = null, onView }: ListProps) {
  return (
    <ul className="report-files">
      {files.map((file) => (
        <li key={file.name}>
          {file.exists ? (
            <a href={api.reportUrl(slug, file.name)} download>
              {file.name}
            </a>
          ) : (
            <span className="missing">{file.name}</span>
          )}
          <span className="about">
            {ABOUT[file.name] ?? file.name}
            {file.name === "report.md" && version !== null ? ` · v${version}` : ""}
          </span>
          <span className="when">{file.exists ? writtenAt(file) : "not written yet"}</span>
          {onView && file.exists && fileKind(file.name) !== null ? (
            <button
              type="button"
              className="view"
              aria-pressed={viewing === file.name}
              aria-label={`View ${file.name}`}
              onClick={() => onView(file.name)}
            >
              View
            </button>
          ) : (
            <span />
          )}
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
