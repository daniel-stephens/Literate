// The metadata view of the gathered papers (H13-8): how the library spreads over years, venues,
// authors, sources and ways of being found, each value with its count and, when pressed, its
// papers. Built from the paper list (`GET /projects/{slug}/papers`); nothing else is asked.
import { useId, useState } from "react";
import { api } from "../../api";
import { useLoad } from "../../data/useLoad";
import { PaperLink, type OpenPaper } from "../../PaperUpload";
import { metadataGroups, paperCount, type MetadataGroup, type MetadataValue } from "./paperMetadata";

interface Props {
  slug: string;
  /** How many papers the review has (the status's count): the list is read again when it changes. */
  papers: number;
  onOpen: OpenPaper;
}

export default function LibraryMetadata({ slug, papers: count, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  const id = useId();
  // nothing is read until the view is asked for; read again when the library's size changes
  const loaded = useLoad(open ? `papers:${slug}` : null, () => api.papers(slug), { revision: count });
  const papers = loaded.data === null ? null : Array.isArray(loaded.data.papers) ? loaded.data.papers : [];
  const error = loaded.error;

  return (
    <section className="library-metadata" aria-labelledby={id}>
      <div className="metadata-head">
        <div>
          <h2 id={id}>What the library holds</h2>
          <p className="quiet">The papers by year, venue, author, source and how they were found.</p>
        </div>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? `${id}-body` : undefined}
          onClick={() => setOpen((on) => !on)}
        >
          {open ? "Hide the counts" : "Show the counts"}
        </button>
      </div>
      {open && (
        <div id={`${id}-body`} className="metadata-body">
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {papers === null ? (
            !error && <p className="quiet">Loading…</p>
          ) : papers.length === 0 ? (
            <p className="quiet">No papers yet: there is nothing to count.</p>
          ) : (
            <div className="metadata-groups">
              {metadataGroups(papers).map((group) => (
                <Group key={group.id} group={group} total={papers.length} onOpen={onOpen} />
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

function Group({ group, total, onOpen }: { group: MetadataGroup; total: number; onOpen: OpenPaper }) {
  const [all, setAll] = useState(false);
  const [chosen, setChosen] = useState<string | null>(null);
  const id = useId();
  const limited = group.first !== null && group.values.length > group.first && !all;
  const shown = limited ? group.values.slice(0, group.first ?? undefined) : group.values;
  const most = Math.max(1, ...group.values.map((value) => value.papers.length));
  return (
    <section className="metadata-group" aria-labelledby={id}>
      <h3 id={id}>{group.label}</h3>
      <p className="hint">
        {group.once
          ? `${group.values.length} ${group.values.length === 1 ? "value" : "values"} across ${paperCount(total)}`
          : "A paper counts once for each of its authors."}
      </p>
      <ul className="metadata-values">
        {shown.map((value) => (
          <Value
            key={value.key}
            value={value}
            most={most}
            open={chosen === value.key}
            onToggle={() => setChosen((was) => (was === value.key ? null : value.key))}
            onOpen={onOpen}
          />
        ))}
      </ul>
      {group.first !== null && group.values.length > group.first && (
        <button type="button" className="link" onClick={() => setAll((on) => !on)}>
          {all ? `Show the ${group.first} most frequent` : `Show all ${group.values.length}`}
        </button>
      )}
    </section>
  );
}

function Value({
  value,
  most,
  open,
  onToggle,
  onOpen,
}: {
  value: MetadataValue;
  most: number;
  open: boolean;
  onToggle: () => void;
  onOpen: OpenPaper;
}) {
  const count = value.papers.length;
  return (
    <li>
      <button
        type="button"
        className="metadata-value"
        aria-expanded={open}
        aria-label={`${value.label}: ${paperCount(count)}`}
        onClick={onToggle}
      >
        <span className="metadata-label" title={value.label}>
          {value.label}
        </span>
        <span className="metadata-bar" aria-hidden="true">
          <span style={{ width: `${(count / most) * 100}%` }} />
        </span>
        <span className="metadata-count">{count}</span>
      </button>
      {open && (
        <ul className="metadata-papers" aria-label={`Papers: ${value.label}`}>
          {value.papers.map((paper) => (
            <li key={paper.id}>
              <PaperLink paper={paper} onOpen={() => onOpen(paper, true)} />
              {typeof paper.year === "number" && <span className="quiet"> · {paper.year}</span>}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}
