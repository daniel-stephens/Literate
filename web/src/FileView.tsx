// One export file shown on the page (H5-18): Markdown as headings, lists, tables and code; CSV as a
// table; JSON indented; BibTeX and other text as it is. The pieces come from fileFormats.ts and are
// rendered as React elements only, so nothing in a file becomes HTML.
import { Fragment, useEffect, useState } from "react";
import { api } from "./api";
import { csv, fileKind, markdown, prettyJson, type Block, type Inline } from "./fileFormats";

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
          <Content name={name} text={text} />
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
    default:
      return <pre className="file-text">{text}</pre>;
  }
}

function Markdown({ blocks }: { blocks: Block[] }) {
  return (
    <div className="file-md">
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
      const items = block.items.map((item, i) => (
        <li key={i}>
          <Inlines pieces={item} />
        </li>
      ));
      return block.ordered ? <ol>{items}</ol> : <ul>{items}</ul>;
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
      return (
        <pre className="file-text" data-lang={block.lang || undefined}>
          {block.text}
        </pre>
      );
  }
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
  if (rows.length === 0) return <p className="hint">The file is empty.</p>;
  const [head, ...body] = rows;
  const shown = body.slice(0, MAX_ROWS);
  const more = body.length - shown.length;
  return (
    <>
      <p className="hint">{body.length === 1 ? "1 row" : `${body.length} rows`}</p>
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
      {more > 0 && (
        <p className="hint">
          {more === 1 ? "1 more row is" : `${more} more rows are`} in the download.
        </p>
      )}
    </>
  );
}
