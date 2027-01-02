// One export file shown on the page (H5-18): Markdown as headings, lists, tables and code, with the
// PRISMA flowchart drawn (H9-1b); CSV as a table with a row filter; JSON indented; BibTeX as a list
// of references; other text as it is. A file shown in any form but its own text can be switched to
// its source. The pieces come from fileFormats.ts and are rendered as React elements only, so
// nothing in a file becomes HTML.
import { Fragment, useEffect, useId, useMemo, useState } from "react";
import { api } from "../../api";
import { bibtex, csv, fileKind, flowchart, markdown, prettyJson, type BibEntry, type Block, type Inline } from "./fileFormats";
import FlowDiagram from "./FlowDiagram";

/** Rows drawn for a CSV file; the rest stay in the download. */
export const MAX_ROWS = 500;

interface Props {
  slug: string;
  name: string;
  onClose: () => void;
}

/** Keyed by the file's name and when it was written, so another file or a new export loads afresh. */
export default function FileView({ slug, name, onClose }: Props) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [source, setSource] = useState(false);
  // a .bib file with no entry that can be read is shown as its text, like a .txt
  const formatted = useMemo(() => {
    const kind = fileKind(name);
    if (text === null || kind === null || kind === "text") return false;
    return kind !== "bibtex" || bibtex(text).length > 0;
  }, [name, text]);

  useEffect(() => {
    let current = true;
    api
      .reportText(slug, name)
      .then((loaded) => current && setText(loaded))
      .catch((err: Error) => current && setError(err.message));
    return () => {
      current = false;
    };
  }, [slug, name]);

  return (
    <section className="file-view" aria-label={`Viewing ${name}`}>
      <div className="file-view-head">
        <h3>{name}</h3>
        {formatted && (
          // its name stays the same and aria-pressed says which view is on (WCAG 2.5.3)
          <button type="button" aria-pressed={source} onClick={() => setSource(!source)}>
            Show the source
          </button>
        )}
        <a href={api.reportUrl(slug, name)} download>
          Download
        </a>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      {error ? (
        <p className="error" role="alert">
          {error}
        </p>
      ) : text === null ? (
        <p className="hint">Loading…</p>
      ) : (
        <div className="file-view-body">
          {source ? <pre className="file-text">{text}</pre> : <Content name={name} text={text} />}
        </div>
      )}
    </section>
  );
}

function Content({ name, text }: { name: string; text: string }) {
  switch (fileKind(name)) {
    case "markdown":
      return <Markdown blocks={markdown(text)} />;
    case "csv":
      return <CsvTable rows={csv(text)} />;
    case "json":
      return <pre className="file-text">{prettyJson(text)}</pre>;
    case "bibtex":
      return <References entries={bibtex(text)} text={text} />;
    default:
      return <pre className="file-text">{text}</pre>;
  }
}

/** Markdown blocks as React elements (never raw HTML); also the chat's agent replies (#1086). */
export function Markdown({ blocks, className = "file-md" }: { blocks: Block[]; className?: string }) {
  return (
    <div className={className}>
      {blocks.map((block, i) => (
        <BlockView key={i} block={block} />
      ))}
    </div>
  );
}

function BlockView({ block }: { block: Block }) {
  switch (block.kind) {
    case "heading": {
      // the file's own # is a level below the viewer's heading
      const Tag = `h${Math.min(block.level + 3, 6)}` as "h4" | "h5" | "h6";
      return (
        <Tag>
          <Inlines pieces={block.inlines} />
        </Tag>
      );
    }
    case "para":
      return (
        <p>
          <Inlines pieces={block.inlines} />
        </p>
      );
    case "list": {
      const items = block.items.map((item, i) => {
        const sub = block.sub?.[i];
        const subItems = sub?.items.map((piece, k) => (
          <li key={k}>
            <Inlines pieces={piece} />
          </li>
        ));
        return (
          <li key={i}>
            <Inlines pieces={item} />
            {sub && (sub.ordered ? <ol start={sub.start}>{subItems}</ol> : <ul>{subItems}</ul>)}
          </li>
        );
      });
      return block.ordered ? <ol start={block.start}>{items}</ol> : <ul>{items}</ul>;
    }
    case "table":
      return (
        <div className="file-table">
          <table className="data">
            <thead>
              <tr>
                {block.head.map((cell, i) => (
                  <th key={i} scope="col">
                    <Inlines pieces={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, i) => (
                    <td key={i}>
                      <Inlines pieces={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "code":
      return <Code lang={block.lang} text={block.text} />;
  }
}

/** A fenced block: a Mermaid flowchart this page can read is drawn; anything else is its text. */
function Code({ lang, text }: { lang: string; text: string }) {
  const flow = useMemo(() => (lang === "mermaid" ? flowchart(text) : null), [lang, text]);
  if (flow) return <FlowDiagram flow={flow} label="Flow diagram" />;
  return (
    <pre className="file-text" data-lang={lang || undefined}>
      {text}
    </pre>
  );
}

function Inlines({ pieces }: { pieces: Inline[] }) {
  return (
    <>
      {pieces.map((piece, i) => {
        switch (piece.kind) {
          case "text":
            return <Fragment key={i}>{piece.text}</Fragment>;
          case "code":
            return <code key={i}>{piece.text}</code>;
          case "strong":
            return (
              <strong key={i}>
                <Inlines pieces={piece.children} />
              </strong>
            );
          case "em":
            return (
              <em key={i}>
                <Inlines pieces={piece.children} />
              </em>
            );
          case "link":
            // a web address (in a chat reply) opens in a new tab; never a script (#1086)
            if (piece.href)
              return (
                <a key={i} href={piece.href} target="_blank" rel="noopener noreferrer" title={piece.title ?? piece.href}>
                  <Inlines pieces={piece.children} />
                </a>
              );
            // a path inside the project folder: shown as text, with its title as a hint
            return (
              <span key={i} className="file-ref" title={piece.title ?? undefined}>
                <Inlines pieces={piece.children} />
              </span>
            );
        }
      })}
    </>
  );
}

function CsvTable({ rows }: { rows: string[][] }) {
  const [find, setFind] = useState("");
  const box = useId();
  if (rows.length === 0) return <p className="hint">The file is empty.</p>;
  const [head, ...body] = rows;
  const needle = find.trim().toLowerCase();
  const matching = needle ? body.filter((row) => row.some((cell) => cell.toLowerCase().includes(needle))) : body;
  const shown = matching.slice(0, MAX_ROWS);
  const more = matching.length - shown.length;
  const count = body.length === 1 ? "1 row" : `${body.length} rows`;
  return (
    <>
      <div className="file-filter">
        <label htmlFor={box}>Filter rows</label>
        <input id={box} type="search" value={find} onChange={(e) => setFind(e.target.value)} />
        <p className="hint" role="status">
          {needle ? `${matching.length} of ${count} ${matching.length === 1 ? "matches" : "match"}` : count}
        </p>
      </div>
      {shown.length > 0 && (
        <div className="file-table">
          <table className="data">
            <thead>
              <tr>
                {head.map((cell, i) => (
                  <th key={i} scope="col">
                    {cell}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((row, r) => (
                <tr key={r}>
                  {row.map((cell, i) => (
                    <td key={i}>{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {more > 0 && (
        <p className="hint">
          {more === 1 ? "1 more" : `${more} more`}
          {needle ? " matching" : ""}
          {more === 1 ? " row is" : " rows are"} in the download.
        </p>
      )}
    </>
  );
}

/** A link for a reference: its DOI, an http(s) URL, or its arXiv page; nothing else becomes a link. */
function referenceLink(fields: Record<string, string>): { href: string; text: string } | null {
  if (fields.doi) return { href: `https://doi.org/${fields.doi.split("/").map(encodeURIComponent).join("/")}`, text: `doi:${fields.doi}` };
  if (/^https?:\/\//i.test(fields.url ?? "")) return { href: fields.url, text: "Open the page" };
  if (fields.eprint && fields.archiveprefix?.toLowerCase() === "arxiv") {
    return { href: `https://arxiv.org/abs/${encodeURIComponent(fields.eprint)}`, text: `arXiv:${fields.eprint}` };
  }
  return null;
}

function References({ entries, text }: { entries: BibEntry[]; text: string }) {
  if (entries.length === 0) return <pre className="file-text">{text}</pre>;
  return (
    <>
      <p className="hint">{entries.length === 1 ? "1 reference" : `${entries.length} references`}</p>
      <ol className="file-refs">
        {entries.map((entry, i) => {
          const f = entry.fields;
          const link = referenceLink(f);
          const facts = [f.author?.split(" and ").join("; "), f.year, f.journal ?? f.booktitle ?? f.publisher].filter(Boolean);
          return (
            <li key={i}>
              <p className="file-ref-title">{f.title || entry.key}</p>
              {facts.length > 0 && <p>{facts.join(" · ")}</p>}
              <p className="hint">
                <code>{entry.key}</code> · {entry.type}
                {link && (
                  <>
                    {" · "}
                    <a href={link.href} target="_blank" rel="noreferrer noopener">
                      {link.text}
                    </a>
                  </>
                )}
              </p>
              {f.abstract && (
                <details>
                  <summary>Abstract</summary>
                  <p className="file-ref-abstract">{f.abstract}</p>
                </details>
              )}
            </li>
          );
        })}
      </ol>
    </>
  );
}
