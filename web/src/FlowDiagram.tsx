// A flowchart drawn on the page (H9-1b): the PRISMA flow of `prisma.md`, read by `flowchart()` in
// fileFormats.ts. The boxes are HTML in a grid, one grid row per row of the chart and one column per
// subgraph, so a long label wraps. In a chart with side boxes (the exclusions) each cell has two
// halves: the boxes the flow runs through on the left, the boxes beside them on the right. The
// arrows are an SVG behind the boxes, measured from them once they are laid out. A screen reader
// gets each box's text and where it leads; the SVG is hidden.
import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Flow, FlowNode } from "./fileFormats";

interface Arrow {
  key: string;
  d: string;
}

/** The grid rows in use, top to bottom: a row of boxes inside the columns, or one across them all. */
function rowsOf(flow: Flow): string[] {
  return [...new Set(flow.nodes.map(rowKey))].sort();
}

/** A box's grid row as a key that sorts top to bottom: its row of the chart, columns before across. */
function rowKey(node: FlowNode): string {
  return `${String(node.layer).padStart(4, "0")} ${node.group === null ? "b" : "a"}`;
}

export default function FlowDiagram({ flow, label }: { flow: Flow; label: string }) {
  const grid = useRef<HTMLDivElement>(null);
  const marker = useId();
  const [arrows, setArrows] = useState<Arrow[]>([]);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const columns = Math.max(flow.groups.length, 1);
  const titled = flow.groups.length > 0 ? 1 : 0; // the columns' titles take the first grid row
  const rows = rowsOf(flow);
  const rowOf = (node: FlowNode) => rows.indexOf(rowKey(node)) + 1 + titled;
  const firstLine = (id: string) => flow.nodes.find((node) => node.id === id)?.lines[0] ?? id;
  /** The arrows drawn sideways, as "from to". */
  const besides = useMemo(() => new Set(flow.nodes.filter((node) => node.beside).map((node) => `${node.beside} ${node.id}`)), [flow]);
  const sided = besides.size > 0;

  useLayoutEffect(() => {
    const root = grid.current;
    if (!root) return;
    const draw = () => {
      const base = root.getBoundingClientRect();
      const boxes = new Map<string, DOMRect>();
      const cellOf = new Map<string, DOMRect>();
      for (const el of root.querySelectorAll<HTMLElement>("[data-node]")) {
        boxes.set(el.dataset.node!, el.getBoundingClientRect());
        cellOf.set(el.dataset.node!, el.closest(".flow-cell")!.getBoundingClientRect());
      }
      const next: Arrow[] = [];
      for (const { from, to } of flow.edges) {
        const a = boxes.get(from);
        const b = boxes.get(to);
        if (!a || !b) continue;
        const key = `${from} ${to}`;
        if (besides.has(key)) {
          // sideways, from the box's right edge to the left edge of the box beside it
          const x1 = a.right - base.left;
          const y1 = a.top + a.height / 2 - base.top;
          const x2 = b.left - base.left - 3; // the arrowhead ends at the box's edge
          const y2 = b.top + b.height / 2 - base.top;
          const mid = (x1 + x2) / 2;
          next.push({ key, d: `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}` });
          continue;
        }
        const x1 = a.left + a.width / 2 - base.left;
        const y1 = a.bottom - base.top;
        const x2 = b.left + b.width / 2 - base.left;
        const y2 = b.top - base.top - 3;
        // straight down to the foot of the row, across in the gap between the rows, and straight
        // down into the box, so the line passes behind no taller box of either row
        const out = Math.max(y1, cellOf.get(from)!.bottom - base.top);
        const into = Math.min(y2, Math.max(out, cellOf.get(to)!.top - base.top));
        const mid = (out + into) / 2;
        // a straight piece of no length would leave the arrowhead without a direction
        const down = out > y1 ? ` L ${x1} ${out}` : "";
        const end = into < y2 ? ` L ${x2} ${y2}` : "";
        next.push({ key, d: `M ${x1} ${y1}${down} C ${x1} ${mid}, ${x2} ${mid}, ${x2} ${into}${end}` });
      }
      // only a change is stored, so drawing does not cause another drawing
      setArrows((old) => (old.length === next.length && old.every((arrow, i) => arrow.d === next[i].d) ? old : next));
      setSize((old) => (old.width === base.width && old.height === base.height ? old : { width: base.width, height: base.height }));
    };
    draw();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(draw);
    watch.observe(root);
    return () => watch.disconnect();
  }, [flow, besides]);

  /** The boxes of one grid cell: the row's boxes of one column, or of no column. */
  const cells = new Map<string, FlowNode[]>();
  for (const node of flow.nodes) {
    const cell = `${rowOf(node)} ${node.group ?? ""}`;
    cells.set(cell, [...(cells.get(cell) ?? []), node]);
  }

  const box = (node: FlowNode) => {
    const leads = flow.edges.filter((edge) => edge.from === node.id).map((edge) => firstLine(edge.to));
    return (
      <div key={node.id} className="flow-node" data-node={node.id}>
        {node.lines.map((line, i) => (
          <span key={i}>{line}</span>
        ))}
        {leads.length > 0 && <span className="visually-hidden">Leads to: {leads.join("; ")}.</span>}
      </div>
    );
  };

  return (
    <figure className="flow" aria-label={label}>
      <div className={flow.groups.length > 1 && sided ? "flow-grid flow-grid-wide" : "flow-grid"} ref={grid} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
        <svg className="flow-lines" width={size.width} height={size.height} aria-hidden="true" focusable="false">
          <defs>
            <marker id={marker} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M 0 0 L 10 5 L 0 10 z" />
            </marker>
          </defs>
          {arrows.map((arrow) => (
            <path key={arrow.key} d={arrow.d} markerEnd={`url(#${marker})`} />
          ))}
        </svg>
        {flow.groups.map((group, column) => (
          <p key={group.id} className="flow-group" style={{ gridRow: 1, gridColumn: column + 1 }}>
            {group.title}
          </p>
        ))}
        {[...cells].map(([cell, nodes]) => {
          const column = flow.groups.findIndex((group) => group.id === nodes[0].group);
          return (
            // the box below both columns sits in the middle, with no half for side boxes
            <div
              key={cell}
              className={sided && (column >= 0 || titled === 0) ? "flow-cell flow-cell-sided" : "flow-cell"}
              style={{ gridRow: rowOf(nodes[0]), gridColumn: column < 0 ? "1 / -1" : column + 1 }}
            >
              <div className="flow-through">{nodes.filter((node) => !node.beside).map(box)}</div>
              {nodes.some((node) => node.beside) && <div className="flow-beside">{nodes.filter((node) => node.beside).map(box)}</div>}
            </div>
          );
        })}
      </div>
    </figure>
  );
}
