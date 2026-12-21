import { describe, expect, it } from "vitest";
import { columnLabel, jsonFacts, mdBlocks, mdInlines, prismaFlow, readBibtex, readFlowchart, tableCells } from "./fileReaders";

describe("Markdown", () => {
  it("reads headings, lists, tables with escaped bars, and fenced code", () => {
    const blocks = mdBlocks(
      ["# Search strategy", "", "Intro with **bold** and `code`.", "", "- one", "- two", "", "| a | b |", "|---|---|", "| x \\| y | 2 |", "", "```mermaid", "flowchart TD", "```"].join("\n"),
    );
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "para", "list", "table", "code"]);
    const table = blocks[3];
    expect(table.kind === "table" && table.rows[0][0]).toEqual([{ kind: "text", text: "x | y" }]);
    const code = blocks[4];
    expect(code.kind === "code" && code.lang).toBe("mermaid");
  });

  it("reads links, emphasis, line breaks and entities, and keeps escapes as text", () => {
    expect(mdInlines("[doi](https://doi.org/1) *it* a<br/>b &amp; \\*not\\*")).toEqual([
      { kind: "link", href: "https://doi.org/1", children: [{ kind: "text", text: "doi" }] },
      { kind: "text", text: " " },
      { kind: "em", children: [{ kind: "text", text: "it" }] },
      { kind: "text", text: " a" },
      { kind: "br" },
      { kind: "text", text: "b & *not*" },
    ]);
    expect(tableCells("| 1 | a \\| b |")).toEqual(["1", "a \\| b"]);
  });
});

describe("flowcharts", () => {
  const PRISMA = `flowchart TD
    db["Records from databases (n = 0)"]
    up["Records uploaded (n = 9)"]
    dup["Duplicates removed (n = 0)"]
    scr["Records screened (n = 9)"]
    exc["Records excluded (n = 1)<br/>manual: 1"]
    db --> dup
    up --> dup
    dup --> scr
    scr --> exc`;

  it("puts each node in the row after the longest path to it", () => {
    const flow = readFlowchart(PRISMA)!;
    expect(flow.nodes.map((n) => [n.id, n.layer])).toEqual([["db", 0], ["up", 0], ["dup", 1], ["scr", 2], ["exc", 3]]);
    expect(flow.nodes.find((n) => n.id === "exc")!.lines).toEqual(["Records excluded (n = 1)", "manual: 1"]);
    expect(flow.edges).toHaveLength(4);
  });

  it("reads chained edges with inline labels, survives a cycle, and refuses other diagrams", () => {
    const flow = readFlowchart('graph TD\n a["A"] --> b["B"] --> c\n c --> a')!;
    expect(flow.nodes.map((n) => n.id)).toEqual(["a", "b", "c"]);
    expect(flow.edges).toEqual([{ from: "a", to: "b" }, { from: "b", to: "c" }, { from: "c", to: "a" }]);
    expect(readFlowchart("sequenceDiagram\n A->>B: hi")).toBeNull();
  });

  it("draws the PRISMA flow from prisma.json", () => {
    const prisma = prismaFlow({
      identification: { records_from_databases: 0, records_from_uploads: 9, records_from_citation_searching: 0, duplicates_removed: 0 },
      screening: { screened: 9, excluded: 1, unsure: 0, excluded_by_criterion: { manual: 1 } },
      inclusion: { included: 8, with_answers: 8, not_retrieved: 0 },
    })!;
    expect(prisma.nodes.find((n) => n.id === "cs")!.layer).toBe(1); // beside duplicates removed
    expect(prisma.nodes.find((n) => n.id === "inc")!.lines).toEqual(["Studies included (n = 8)", "with answers: 8"]);
    expect(prisma.nodes.find((n) => n.id === "exc")!.lines).toEqual(["Records excluded (n = 1)", "manual: 1"]);
    expect(prismaFlow({ other: 1 })).toBeNull();
    expect(jsonFacts({ a: { b: 1, c: [] } })).toEqual([{ path: "a.b", value: "1" }, { path: "a.c", value: "none" }]);
  });
});

describe("BibTeX and columns", () => {
  it("reads entries with nested braces and LaTeX escapes", () => {
    const [entry, second] = readBibtex(
      "@misc{2026Flynt,\n  title = {OrgForge: {IT} Bench},\n  year = {2026},\n  abstract = {96.4\\% noise}\n}\n\n@article{k2, author = \"A. One and B. Two\", year = 2024 }",
    );
    expect(entry).toEqual({ type: "misc", key: "2026Flynt", fields: { title: "OrgForge: IT Bench", year: "2026", abstract: "96.4% noise" } });
    expect(second.fields).toEqual({ author: "A. One and B. Two", year: "2024" });
  });

  it("turns column names into words", () => {
    expect(columnLabel("criterion_text")).toBe("Criterion text");
  });
});
