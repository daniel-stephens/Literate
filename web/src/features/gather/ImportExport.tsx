// Import a database export on the Gather page (H8-2): the person ran a search themselves and
// brings its export (RIS, PubMed .nbib, BibTeX or CSV) with what PRISMA-S asks to report: the
// source, its platform, the exact query, limits, filters and the date (PRISMA 2020 items 6-7;
// Rethlefsen et al., Syst Rev 2021). Each import becomes a search record; duplicates are merged
// on the server and counted from the log. Past imports are listed with their counts.
import { useContext, useEffect, useRef, useState, type FormEvent } from "react";
import { api, type ImportReport, type ImportRun, type ImportSourceType } from "../../api";
import { Held, useCanAct, cannot } from "../../access";

const SOURCE_TYPES: { id: ImportSourceType; label: string }[] = [
  { id: "database", label: "Bibliographic database" },
  { id: "register", label: "Study register" },
  { id: "website", label: "Website" },
  { id: "other", label: "Other source" },
];

/** The export formats the server reads, by extension (ingest/exports.py). */
const ACCEPT = ".ris,.nbib,.txt,.bib,.bibtex,.csv";

/** Today as YYYY-MM-DD in the person's own time zone: a search cannot be dated later. */
function today(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** A file's bytes as base64, without the data-URL prefix. */
export function readBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(reader.error ?? new Error("the file could not be read"));
    reader.readAsDataURL(file);
  });
}

/** One line on what an import did. */
export function importSummary(report: ImportReport): string {
  const records = `${report.records_in_file} ${report.records_in_file === 1 ? "record" : "records"}`;
  const within = report.within_file_duplicates > 0 ? `, ${report.within_file_duplicates} of them within the file` : "";
  return (
    `Imported ${report.file}: ${records}, ${report.added} added to the library, ` +
    `${report.duplicates} ${report.duplicates === 1 ? "duplicate" : "duplicates"} removed${within}.`
  );
}

/** A search to fill the import form in with: what the person ran, and where. */
export interface SearchToImport {
  source: string;
  query: string;
}

interface Props {
  slug: string;
  person: string;
  /** Imports are taken at gather.upload only; elsewhere the past ones are listed. */
  canImport: boolean;
  /** Upload awaits review: an import reopens it (as an upload does), so say so first. */
  reopens?: boolean;
  /** Fill the form in with this search and move to it; a new object fills it in again. */
  search?: SearchToImport | null;
  /** The library changed on the server. */
  onChanged: () => void;
}

export default function ImportExport({ slug, person, canImport, reopens = false, search = null, onChanged }: Props) {
  const [imports, setImports] = useState<ImportRun[] | null>(null);
  const [missing, setMissing] = useState<{ run_id: string; reason: string }[]>([]);
  const [reload, setReload] = useState(0);
  const [file, setFile] = useState<File | null>(null);
  const [source, setSource] = useState("");
  const [query, setQuery] = useState("");
  const [searchedOn, setSearchedOn] = useState("");
  const [platform, setPlatform] = useState("");
  const [limits, setLimits] = useState("");
  const [filters, setFilters] = useState("");
  const [sourceType, setSourceType] = useState<ImportSourceType>("database");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const fileField = useRef<HTMLInputElement>(null);
  const [filled, setFilled] = useState<SearchToImport | null>(null);
  // not while an import is sent: its end empties the form. What that import did, or why it was
  // refused, stays on screen until the next one
  if (search !== null && search !== filled && !busy) {
    setFilled(search);
    setSource(search.source);
    setQuery(search.query);
    setSourceType("database");
    // what was said of another search, its file above all, does not go with this one; only the person
    // knows its date
    setFile(null);
    setPlatform("");
    setLimits("");
    setFilters("");
    setSearchedOn("");
  }
  useEffect(() => {
    const field = fileField.current;
    if (filled === null || field === null) return;
    field.value = "";
    field.focus(); // which also brings the form into view
  }, [filled]);
  const named = useCanAct(person);
  const held = useContext(Held); // a running job: the server refuses an import until it ends

  useEffect(() => {
    let live = true;
    api
      .imports(slug)
      .then((list) => {
        if (!live) return;
        setImports(Array.isArray(list?.imports) ? list.imports : []);
        setMissing(Array.isArray(list?.missing) ? list.missing : []);
      })
      .catch((err: Error) => {
        if (live) setError(`Could not list the imports: ${err.message}`);
      });
    return () => {
      live = false;
    };
  }, [slug, reload]);

  const ready = named && held === null && !busy && file !== null && source.trim() !== "" && query.trim() !== "" && searchedOn !== "";

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || file === null) return;
    setBusy(true);
    setError(null);
    setDone(null);
    const optional = (value: string) => (value.trim() ? value.trim() : null);
    try {
      const report = await api.importExport(slug, {
        by: person.trim(),
        file: file.name,
        content_base64: await readBase64(file),
        source: source.trim(),
        query: query.trim(),
        searched_on: searchedOn,
        platform: optional(platform),
        limits: optional(limits),
        filters: optional(filters),
        source_type: sourceType,
      });
      setDone(importSummary(report));
      setFile(null);
      setQuery("");
      setLimits("");
      setFilters("");
      if (fileField.current) fileField.current.value = "";
      setReload((n) => n + 1);
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="import-export" aria-label="Database exports">
      <h2>Database exports</h2>
      {canImport && (
        <form className="import-form" aria-label="Import a database export" onSubmit={(e) => void submit(e)}>
          <h3>Import a database export</h3>
          <p className="hint">
            Ran a search yourself? Export its results (RIS, PubMed .nbib, BibTeX or CSV) and import them with the
            details a reader needs to repeat the search. Duplicates are merged and counted.
          </p>
          <label className="field">
            Export file
            <input ref={fileField} type="file" accept={ACCEPT} aria-required="true" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </label>
          <div className="import-grid">
            <label className="field">
              Source
              <input value={source} required placeholder="Scopus" onChange={(e) => setSource(e.target.value)} />
            </label>
            <label className="field">
              Date of the search
              <input type="date" value={searchedOn} required max={today()} onChange={(e) => setSearchedOn(e.target.value)} />
            </label>
            <label className="field">
              Platform (optional)
              <input value={platform} placeholder="Ovid, EBSCOhost" onChange={(e) => setPlatform(e.target.value)} />
            </label>
            <label className="field">
              Type of source (optional)
              <select value={sourceType} onChange={(e) => setSourceType(e.target.value as ImportSourceType)}>
                {SOURCE_TYPES.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label className="field">
            Query, exactly as run
            <textarea rows={3} value={query} required onChange={(e) => setQuery(e.target.value)} />
          </label>
          <div className="import-grid">
            <label className="field">
              Limits (optional)
              <input value={limits} placeholder="2018–2025, English" onChange={(e) => setLimits(e.target.value)} />
            </label>
            <label className="field">
              Filters (optional)
              <input value={filters} placeholder="A published search filter" onChange={(e) => setFilters(e.target.value)} />
            </label>
          </div>
          <div className="actions">
            <button type="submit" disabled={!ready}>
              {busy ? "Importing…" : "Import"}
            </button>
          </div>
          {reopens && <p className="hint">Upload is waiting for your approval: importing reopens it for review.</p>}
          {named && held && <p className="hint">{held} You can import once it has finished.</p>}
          {!named && <p className="hint">{cannot("import")}</p>}
        </form>
      )}
      {done && (
        <p className="notice" role="status">
          {done}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {imports !== null && imports.length === 0 && missing.length === 0 && (
        <p className="quiet">No export imported yet.</p>
      )}
      {imports !== null && imports.length > 0 && (
        <div className="wide-table">
          <table className="data">
            <caption>Imported searches</caption>
            <thead>
              <tr>
                <th scope="col">Source</th>
                <th scope="col">Searched</th>
                <th scope="col">Query</th>
                <th scope="col">File</th>
                <th scope="col">Records</th>
              </tr>
            </thead>
            <tbody>
              {imports.map((run) => (
                <tr key={run.run_id}>
                  <td>
                    {run.database}
                    {run.platform && <span className="hint"> via {run.platform}</span>}
                  </td>
                  <td>{run.searched_on ?? "—"}</td>
                  <td>
                    <code>{run.query}</code>
                    {(run.limits || run.filters) && (
                      <span className="hint">
                        {" "}
                        {[run.limits && `Limits: ${run.limits}`, run.filters && `Filters: ${run.filters}`].filter(Boolean).join(" · ")}
                      </span>
                    )}
                  </td>
                  <td>{run.file ?? "—"}</td>
                  <td>{run.records_in_file ?? run.hits}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {missing.length > 0 && (
        <ul className="error">
          {missing.map((m) => (
            <li key={m.run_id}>
              Import {m.run_id} cannot be read: {m.reason}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
