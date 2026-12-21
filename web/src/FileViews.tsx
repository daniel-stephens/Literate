// How the Synthesis page's preview draws each report file (fileReaders.ts reads them): Markdown with
// its tables and any Mermaid flowchart drawn as a diagram, prisma.json as the PRISMA flow and its
// counts, BibTeX as a reference list, CSV as a table to filter. Every view can show the source.
import { Fragment, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import {
  columnLabel,
  jsonFacts,
  mdBlocks,
  parseCsv,
  prismaFlow,
  readBibtex,
  readFlowchart,
  type Flow,
  type MdBlock,
  type MdInline,
} from "./fileReaders";

/** The view for ``name`` holding ``text``, with a switch to the file's source. */
export default function FileView({ name, text }: { name: string; text: string }) {
  const [source, setSource] = useState(false);
  let view: ReactNode;
  if (name.endsWith(".csv")) view = <CsvView text={text} />;
  else if (name.endsWith(".json")) view = <JsonView text={text} />;
  else if (name.endsWith(".bib")) view = <BibView text={text} />;
  else if (name.endsWith(".md")) view = <MarkdownView text={text} />;
  else view = <pre className="preview-text">{text}</pre>;
  return (
    <div className="file-view">
      <div className="file-view-bar">
        <button type="button" className="link" aria-pressed={source} onClick={() => setSource((on) => !on)}>
          {source ? "Show the formatted view" : "Show the source"}
        </button>
      </div>
      {source ? <pre className="preview-text">{text}</pre> : view}
    </div>
  );
}

// ---- Markdown -----------------------------------------------------------------------------------

function Inlines({ pieces }: { pieces: MdInline[] }) {
  return (
    <>
      {pieces.map((p, i) => {
        switch (p.kind) {
          case "text":
            return <Fragment key={i}>{p.text}</Fragment>;
          case "strong":
            return (
              <strong key={i}>
                <Inlines pieces={p.children} />
              </strong>
            );
          case "em":
            return (
              <em key={i}>
                <Inlines pieces={p.children} />
              </em>
            );
          case "code":
            return <code key={i}>{p.text}</code>;
          case "br":
            return <br key={i} />;
          case "link":
            return /^https?:\/\//.test(p.href) ? (
              <a key={i} href={p.href} target="_blank" rel="noreferrer">
                <Inlines pieces={p.children} />
              </a>
            ) : (
              <Inlines key={i} pieces={p.children} />
            );
        }
      })}
    </>
  );
}

export function MarkdownView({ text }: { text: string }) {
  return (
    <div className="md-view">
      {mdBlocks(text).map((block, i) => (
        <MdBlockView key={i} block={block} />
      ))}
    </div>
  );
}

function MdBlockView({ block }: { block: MdBlock }) {
  switch (block.kind) {
    case "heading": {
      const Tag = `h${Math.min(block.level + 1, 6)}` as "h2";
      return (
        <Tag className={`md-h${block.level}`}>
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
    case "quote":
      return (
        <blockquote>
          <Inlines pieces={block.inlines} />
        </blockquote>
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
        <div className="md-table">
          <table className="data">
            <thead>
              <tr>
                {block.header.map((cell, i) => (
                  <th key={i} scope="col">
                    <Inlines pieces={cell} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, r) => (
                <tr key={r}>
                  {block.header.map((_, c) => (
                    <td key={c}>
                      <Inlines pieces={row[c] ?? []} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "code": {
      const flow = block.lang === "mermaid" ? readFlowchart(block.text) : null;
      if (flow) return <FlowDiagram flow={flow} />;
      return (
        <pre className="preview-text md-code">
          <code>{block.text}</code>
        </pre>
      );
    }
  }
}

// ---- flow diagrams ------------------------------------------------------------------------------

/** A flowchart drawn top to bottom: one row of boxes per layer, arrows measured from the boxes. */
export function FlowDiagram({ flow }: { flow: Flow }) {
  const box = useRef<HTMLDivElement>(null);
  const [paths, setPaths] = useState<{ d: string; key: string }[]>([]);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const layers = Math.max(0, ...flow.nodes.map((n) => n.layer)) + 1;
  const rows = Array.from({ length: layers }, (_, l) => flow.nodes.filter((n) => n.layer === l));

  useLayoutEffect(() => {
    const root = box.current;
    if (!root) return;
    const draw = () => {
      const base = root.getBoundingClientRect();
      const at = (id: string) => root.querySelector<HTMLElement>(`[data-node="${CSS.escape(id)}"]`)?.getBoundingClientRect();
      const next: { d: string; key: string }[] = [];
      for (const { from, to } of flow.edges) {
        const a = at(from);
        const b = at(to);
        if (!a || !b) continue;
        const x1 = a.left + a.width / 2 - base.left;
        const y1 = a.bottom - base.top;
        const x2 = b.left + b.width / 2 - base.left;
        const y2 = b.top - base.top - 2;
        const mid = (y1 + y2) / 2;
        next.push({ key: `${from}-${to}`, d: `M ${x1} ${y1} C ${x1} ${mid}, ${x2} ${mid}, ${x2} ${y2}` });
      }
      setPaths(next);
      setSize({ w: base.width, h: base.height });
    };
    draw();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(draw);
    watch.observe(root);
    return () => watch.disconnect();
  }, [flow]);

  return (
    <figure className="flow" aria-label="Flow diagram">
      <div className="flow-rows" ref={box}>
        <svg className="flow-lines" width={size.w} height={size.h} aria-hidden="true">
          <defs>
            <marker id="flow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" />
            </marker>
          </defs>
          {paths.map((p) => (
            <path key={p.key} d={p.d} markerEnd="url(#flow-arrow)" />
          ))}
        </svg>
        {rows.map((row, l) => (
          <div key={l} className="flow-row">
            {row.map((node) => (
              <div key={node.id} className="flow-node" data-node={node.id}>
                {node.lines.map((line, i) => (i === 0 ? <strong key={i}>{line}</strong> : <span key={i}>{line}</span>))}
              </div>
            ))}
          </div>
        ))}
      </div>
    </figure>
  );
}

// ---- JSON (prisma.json) -------------------------------------------------------------------------

function JsonView({ text }: { text: string }) {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return <pre className="preview-text">{text}</pre>; // not valid JSON: as written
  }
  const flow = prismaFlow(value);
  const facts = jsonFacts(value);
  return (
    <div className="md-view">
      {flow && (
        <>
          <h2 className="md-h1">PRISMA flow</h2>
          <FlowDiagram flow={flow} />
        </>
      )}
      <h2 className="md-h2">{flow ? "Every count" : "Values"}</h2>
      <div className="md-table">
        <table className="data">
          <tbody>
            {facts.map((f) => (
              <tr key={f.path}>
                <th scope="row">{f.path.split(".").map(columnLabel).join(" › ")}</th>
                <td className="num">{f.value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ---- BibTeX -------------------------------------------------------------------------------------

function BibView({ text }: { text: string }) {
  const entries = readBibtex(text);
  if (!entries.length) return <pre className="preview-text">{text}</pre>;
  return (
    <div className="md-view">
      <p className="hint">{entries.length === 1 ? "1 reference" : `${entries.length} references`}</p>
      <ol className="bib-list">
        {entries.map((e) => {
          const f = e.fields;
          const venue = f.journal || f.booktitle || f.publisher || (f.archiveprefix && f.eprint ? `${f.archiveprefix} ${f.eprint}` : "");
          const link = f.doi ? `https://doi.org/${f.doi}` : f.url || (f.archiveprefix?.toLowerCase() === "arxiv" && f.eprint ? `https://arxiv.org/abs/${f.eprint}` : "");
          return (
            <li key={e.key}>
              <p className="bib-title">{f.title || e.key}</p>
              <p className="bib-meta">
                {[f.author?.replaceAll(" and ", "; "), f.year, venue].filter(Boolean).join(" · ")}
                {link && (
                  <>
                    {" · "}
                    <a href={link} target="_blank" rel="noreferrer">
                      {f.doi ? `doi:${f.doi}` : "Open"}
                    </a>
                  </>
                )}
              </p>
              <p className="bib-key">
                <code>{e.key}</code> · {e.type}
              </p>
              {f.abstract && (
                <details>
                  <summary>Abstract</summary>
                  <p>{f.abstract}</p>
                </details>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

// ---- CSV ----------------------------------------------------------------------------------------

/** How many CSV rows the preview draws; the download has them all. */
const PREVIEW_ROWS = 500;

function CsvView({ text }: { text: string }) {
  const [find, setFind] = useState("");
  const [header = [], ...rows] = parseCsv(text);
  const needle = find.trim().toLowerCase();
  const matching = needle ? rows.filter((r) => r.some((cell) => cell.toLowerCase().includes(needle))) : rows;
  return (
    <div className="csv-view">
      <div className="csv-tools">
        <p className="hint">
          {rows.length === 1 ? "1 row" : `${rows.length} rows`}, {header.length} columns
          {needle ? ` · ${matching.length} matching` : ""}
          {matching.length > PREVIEW_ROWS ? `; the first ${PREVIEW_ROWS} are shown here, the download has them all` : ""}
        </p>
        <input type="search" placeholder="Filter rows" aria-label="Filter rows" value={find} onChange={(e) => setFind(e.target.value)} />
      </div>
      <div className="preview-table">
        <table className="data">
          <thead>
            <tr>
              {header.map((h, i) => (
                <th key={i} scope="col" title={h}>
                  <span className="col-label">{columnLabel(h)}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {matching.slice(0, PREVIEW_ROWS).map((r, i) => (
              <tr key={i}>
                {header.map((_, j) => (
                  <td key={j} className={/^-?\d+(\.\d+)?$/.test(r[j] ?? "") ? "num" : undefined}>
                    {r[j] ?? ""}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
