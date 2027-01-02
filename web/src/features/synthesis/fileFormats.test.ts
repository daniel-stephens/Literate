import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { bibtex, csv, fileKind, flowchart, inlines, markdown, prettyJson, type Flow } from "./fileFormats";

/** A file the real exporter wrote (`tests/export/test_viewer_fixtures.py` keeps it current). */
const fixture = (name: string) => readFileSync(`../tests/fixtures/viewer/${name}`, "utf-8");
/** The Mermaid block of a `prisma.md`. */
const mermaid = (file: string) => markdown(file).flatMap((block) => (block.kind === "code" && block.lang === "mermaid" ? [block.text] : []))[0];
const node = (flow: Flow, id: string) => flow.nodes.find((n) => n.id === id)!;
/** Every box is below the box that points at it, or in its row when it is drawn beside it. */
function below(flow: Flow) {
  for (const { from, to } of flow.edges) {
    if (node(flow, to).beside === from) expect(node(flow, to).layer).toBe(node(flow, from).layer);
    else expect(node(flow, to).layer).toBeGreaterThan(node(flow, from).layer);
  }
}

describe("fileKind", () => {
  it("shows Markdown, CSV, JSON and BibTeX, and not the zip", () => {
    expect(fileKind("methods.md")).toBe("markdown");
    expect(fileKind("appraisal.csv")).toBe("csv");
    expect(fileKind("prisma.json")).toBe("json");
    expect(fileKind("references.bib")).toBe("bibtex");
    expect(fileKind("notes.txt")).toBe("text");
    expect(fileKind("availability.zip")).toBeNull();
    expect(fileKind("md")).toBeNull(); // a name with no dot has no extension
  });
});

describe("inlines", () => {
  it("reads code, bold, italic, links with titles, escapes and entities", () => {
    expect(inlines("Version [2](../protocol/q.yaml \"protocol.version\") of `literate` is **final**, *not* \\*raw\\* &amp; &lt;ok&gt;")).toEqual([
      { kind: "text", text: "Version " },
      { kind: "link", children: [{ kind: "text", text: "2" }], title: "protocol.version" },
      { kind: "text", text: " of " },
      { kind: "code", text: "literate" },
      { kind: "text", text: " is " },
      { kind: "strong", children: [{ kind: "text", text: "final" }] },
      { kind: "text", text: ", " },
      { kind: "em", children: [{ kind: "text", text: "not" }] },
      { kind: "text", text: " *raw* & <ok>" },
    ]);
  });

  it("reads code spans of longer backtick runs, as the strategy export writes them", () => {
    // strategy.py `_code`: a term holding a backtick is wrapped in a longer run, padded when it
    // starts or ends with one.
    expect(inlines("term ``child`s`` and ``` `` x ``` end")).toEqual([
      { kind: "text", text: "term " },
      { kind: "code", text: "child`s" },
      { kind: "text", text: " and " },
      { kind: "code", text: "`` x" },
      { kind: "text", text: " end" },
    ]);
    expect(inlines("`` `a` ``")).toEqual([{ kind: "code", text: "`a`" }]);
    expect(inlines("an ``unclosed run")).toEqual([{ kind: "text", text: "an ``unclosed run" }]);
  });

  it("keeps a lone star or bracket as text", () => {
    expect(inlines("2 * 3 and [sic] and a*")).toEqual([{ kind: "text", text: "2 * 3 and [sic] and a*" }]);
  });
});

describe("markdown", () => {
  it("reads headings, paragraphs, both lists, tables and fenced code", () => {
    const source = [
      "# PRISMA 2020 flow",
      "",
      "Protocol v2.",
      "Every number is computed.",
      "",
      "```mermaid",
      "flowchart TD",
      '    a["<b>x</b>"] --> b',
      "```",
      "",
      "- one",
      "  wrapped",
      "- two",
      "1. first",
      "2. second",
      "",
      "| # | Topic | Where |",
      "|---|---|---|",
      "| 1 | Title \\| name | `a|b` |",
      "| 2 | Abstract |  |",
      "",
      "After.",
    ].join("\n");
    expect(markdown(source)).toEqual([
      { kind: "heading", level: 1, inlines: [{ kind: "text", text: "PRISMA 2020 flow" }] },
      { kind: "para", inlines: [{ kind: "text", text: "Protocol v2. Every number is computed." }] },
      { kind: "code", lang: "mermaid", text: 'flowchart TD\n    a["<b>x</b>"] --> b' },
      { kind: "list", ordered: false, items: [[{ kind: "text", text: "one wrapped" }], [{ kind: "text", text: "two" }]] },
      { kind: "list", ordered: true, items: [[{ kind: "text", text: "first" }], [{ kind: "text", text: "second" }]] },
      {
        kind: "table",
        head: [[{ kind: "text", text: "#" }], [{ kind: "text", text: "Topic" }], [{ kind: "text", text: "Where" }]],
        rows: [
          [[{ kind: "text", text: "1" }], [{ kind: "text", text: "Title | name" }], [{ kind: "code", text: "a|b" }]],
          [[{ kind: "text", text: "2" }], [{ kind: "text", text: "Abstract" }], []],
        ],
      },
      { kind: "para", inlines: [{ kind: "text", text: "After." }] },
    ]);
  });

  it("closes a longer fence only on a run at least as long, as the strategy export writes it", () => {
    const source = ["````text", 'title:"a ``` b"', "```", "````", "", "## After"].join("\n");
    expect(markdown(source)).toEqual([
      { kind: "code", lang: "text", text: 'title:"a ``` b"\n```' },
      { kind: "heading", level: 2, inlines: [{ kind: "text", text: "After" }] },
    ]);
  });

  it("reads an escaped pipe inside inline code in a table cell as a pipe", () => {
    // The checklist exporters escape every `|` in a cell, also inside backticks.
    const source = ["| Item | Text |", "| --- | --- |", "| 5 | `a\\|b` and c\\|d |"].join("\n");
    expect(markdown(source)).toEqual([
      {
        kind: "table",
        head: [[{ kind: "text", text: "Item" }], [{ kind: "text", text: "Text" }]],
        rows: [[[{ kind: "text", text: "5" }], [{ kind: "code", text: "a|b" }, { kind: "text", text: " and c|d" }]]],
      },
    ]);
  });

  it("splits a table row at every pipe after a lone or escaped backtick", () => {
    const source = ["| a | b |", "| --- | --- |", "| x ` y | z |", "| \\` w | v |"].join("\n");
    const [table] = markdown(source);
    expect(table.kind === "table" && table.rows).toEqual([
      [[{ kind: "text", text: "x ` y" }], [{ kind: "text", text: "z" }]],
      [[{ kind: "text", text: "` w" }], [{ kind: "text", text: "v" }]],
    ]);
  });

  it("reads a line starting with a pipe but no separator as text", () => {
    expect(markdown("| not a table")).toEqual([{ kind: "para", inlines: [{ kind: "text", text: "| not a table" }] }]);
  });
});

describe("csv", () => {
  it("keeps quoted commas, doubled quotes and line breaks in their cells", () => {
    const source = '﻿id,quote,reason\r\np-1,"He said ""stop"", then left","two\nlines"\r\np-2,plain,\n';
    expect(csv(source)).toEqual([
      ["id", "quote", "reason"],
      ["p-1", 'He said "stop", then left', "two\nlines"],
      ["p-2", "plain", ""],
    ]);
  });

  it("reads an empty file as no rows", () => {
    expect(csv("")).toEqual([]);
  });

  it("keeps a last row that is one quoted empty field with no line break after it", () => {
    expect(csv('a\n""')).toEqual([["a"], [""]]);
  });
});

describe("prettyJson", () => {
  it("indents valid JSON and leaves anything else as it is", () => {
    expect(prettyJson('{"a":[1,2]}')).toBe('{\n  "a": [\n    1,\n    2\n  ]\n}');
    expect(prettyJson("{broken")).toBe("{broken");
  });
});

describe("flowchart", () => {
  it("reads the simple PRISMA flow as the exporter writes it: every box, its lines and every arrow", () => {
    const flow = flowchart(mermaid(fixture("prisma.md")))!;
    expect(flow.nodes.map((n) => n.id)).toEqual(["db", "up", "cs", "dup", "scr", "exc", "uns", "nr", "inc", "wait"]);
    expect(flow.groups).toEqual([]);
    expect(flow.nodes.every((n) => n.group === null)).toBe(true);
    expect(node(flow, "exc").lines).toEqual(["Records excluded (n = 25)", "E1: 20", "E2: 5"]);
    expect(flow.edges).toHaveLength(9);
    expect(flow.edges).toContainEqual({ from: "scr", to: "inc" });
    // where records leave the flow, the box sits beside its source; "not retrieved" is the one
    // box after "included", so it stays below
    expect(flow.nodes.filter((n) => n.beside).map((n) => [n.id, n.beside])).toEqual([["exc", "scr"], ["uns", "scr"], ["wait", "dup"]]);
    expect(node(flow, "nr").layer).toBe(node(flow, "inc").layer + 1);
    below(flow);
    // citation searching feeds "screened" from the row just above it, beside "duplicates removed"
    expect(node(flow, "cs").layer).toBe(node(flow, "dup").layer);
    expect(node(flow, "db").layer).toBe(0);
  });

  it("reads the PRISMA 2020 flow: two titled columns, the included box below both, escapes undone", () => {
    const flow = flowchart(mermaid(fixture("prisma_2020.md")))!;
    expect(flow.groups).toEqual([
      { id: "dr", title: "Identification of studies via databases and registers" },
      { id: "om", title: "Identification of studies via other methods" },
    ]);
    expect(flow.nodes).toHaveLength(19);
    expect(flow.edges).toHaveLength(18);
    expect(node(flow, "dr_ws").group).toBe("dr");
    expect(node(flow, "om_rx").group).toBe("om");
    // named in both columns, labelled outside them
    expect(node(flow, "inc").group).toBeNull();
    expect(node(flow, "inc").lines).toEqual(["Studies included in review (n = 11)", "Reports of included studies (n = 12)"]);
    expect(node(flow, "id_db").lines).toEqual(["Records identified from:", "Databases (n = 30)", "Registers (n = 0)", 'Scopus "core" & <more>: 30']);
    // each column runs straight down, one box a row, with its exclusions and waits beside it
    const through = (group: string) => flow.nodes.filter((n) => n.group === group && !n.beside).map((n) => [n.id, n.layer]);
    expect(through("dr")).toEqual([["id_db", 0], ["dup", 1], ["dr_scr", 2], ["dr_sought", 3], ["dr_ass", 4]]);
    expect(through("om")).toEqual([["id_om", 0], ["om_scr", 1], ["om_sought", 2], ["om_ass", 3]]);
    expect(flow.nodes.filter((n) => n.beside === "dr_sought").map((n) => n.id)).toEqual(["dr_nr", "dr_wa"]);
    expect(node(flow, "dr_ws").beside).toBe("dup");
    expect(node(flow, "inc").beside).toBeNull(); // two boxes lead to it
    expect(node(flow, "inc").layer).toBe(5);
    below(flow);
  });

  it("is null for anything it does not read, so the text is shown and no diagram has a piece missing", () => {
    expect(flowchart("flowchart TD")).toBeNull(); // no boxes
    expect(flowchart("sequenceDiagram\n  a->>b: hi")).toBeNull();
    expect(flowchart("flowchart LR\n  a --> b")).toBeNull();
    expect(flowchart('flowchart TD\n  a["A"]\n  a -.-> b')).toBeNull();
    expect(flowchart("flowchart TD\n  a(round)")).toBeNull();
    expect(flowchart("flowchart TD\n  subgraph g [G]\n  a --> b")).toBeNull(); // never closed
    expect(flowchart("flowchart TD\n  a --> b\n  end")).toBeNull();
    expect(flowchart("flowchart TD\n  a -->")).toBeNull();
    expect(flowchart('flowchart TD\n  a["A"] b["B"]')).toBeNull();
  });

  it("keeps an arrow typed in a person's text inside the label", () => {
    const flow = flowchart('flowchart TD\n  a["Registry --> export: 3"] --> b["B"]\n  b-->c')!;
    expect(flow.nodes.map((n) => n.lines)).toEqual([["Registry --> export: 3"], ["B"], ["c"]]);
    expect(flow.edges).toEqual([{ from: "a", to: "b" }, { from: "b", to: "c" }]);
  });

  it("uses a box's id when it has no label, skips comments, and survives arrows in a circle", () => {
    const flow = flowchart("flowchart TB\n%% a note\n  a --> b --> c\n  c --> a")!;
    expect(flow.nodes.map((n) => n.lines)).toEqual([["a"], ["b"], ["c"]]);
    expect(flow.nodes.every((n) => n.beside === null)).toBe(true);
    expect(flow.edges).toEqual([{ from: "a", to: "b" }, { from: "b", to: "c" }, { from: "c", to: "a" }]);
    expect(flow.nodes.every((n) => n.layer >= 0 && n.layer < 3)).toBe(true);
  });
});

describe("bibtex", () => {
  it("reads the exporter's entries: types, keys, fields, and its TeX escapes as the characters", () => {
    const [first, second, third, ...rest] = bibtex(fixture("references.bib"));
    expect(rest).toEqual([]);
    expect(first.type).toBe("article");
    expect(first.key).toBe("Lovelace2021Costsp1");
    expect(first.fields.title).toBe("Costs & benefits of {braces}: 50% of $10 at #1, a_b, x^2, ~, and a \\ backslash");
    expect(first.fields.author).toBe("Ada Lovelace and Grace Hopper");
    expect(first.fields.year).toBe("2021");
    expect(first.fields.journal).toBe("Journal of Tests");
    // written as they are by the exporter, read as they are
    expect(first.fields.doi).toBe("10.1000/j_t.2021(3)");
    expect(first.fields.url).toBe("https://example.org/a?b=1&c=2");
    expect(first.fields.abstract).toBe("First line.\nSecond line, with a comma."); // its line breaks stay
    expect(second).toEqual({ type: "misc", key: "TuringNODATEAp2", fields: { title: "A preprint", author: "Alan Turing", eprint: "2101.00001", archiveprefix: "arXiv" } });
    expect(third).toEqual({ type: "misc", key: "NODATEp3", fields: {} });
  });

  it("reads quoted and bare values and grouping braces, as other tools write them", () => {
    expect(bibtex('@Book{k1, Title = "A {B}ook, with \\"quotes\\"", year = 1999, publisher={P}}')).toEqual([
      { type: "book", key: "k1", fields: { title: 'A Book, with \\"quotes\\"', year: "1999", publisher: "P" } },
    ]);
  });

  it("reads nothing from a file it cannot read whole", () => {
    expect(bibtex("")).toEqual([]);
    expect(bibtex("Just some notes.")).toEqual([]);
    expect(bibtex("@misc{a,\n title = {fine}\n}\n@misc{b,\n title = {never closed\n}")).toEqual([]);
    expect(bibtex("@misc{a, title}")).toEqual([]);
    expect(bibtex("@misc{a, title = {x} year = {2001}}")).toEqual([]); // no comma between fields
    expect(bibtex("@misc{a title = {x}}")).toEqual([]);
  });

  it("keeps a numbered list's numbers across blank lines and after a nested item (#1086 R1-2)", () => {
    const t = (text: string) => [{ kind: "text", text }];
    expect(markdown("1. A\n\n2. B\n\n3. C")).toEqual([{ kind: "list", ordered: true, items: [t("A"), t("B"), t("C")] }]);
    expect(markdown("1. A\n   - detail\n2. B")).toEqual([
      { kind: "list", ordered: true, items: [t("A"), t("B")], sub: [{ ordered: false, items: [t("detail")] }, undefined] },
    ]);
    expect(markdown("- a\n  1. x\n  2. y")).toEqual([
      { kind: "list", ordered: false, items: [t("a")], sub: [{ ordered: true, items: [t("x"), t("y")] }] },
    ]);
    expect(markdown("3. C\n4. D")).toEqual([{ kind: "list", ordered: true, items: [t("C"), t("D")], start: 3 }]);
    expect(markdown("- a\n\nAfter.")).toEqual([
      { kind: "list", ordered: false, items: [t("a")] },
      { kind: "para", inlines: t("After.") },
    ]);
  });

  it("keeps a web link's address, and single line breaks when asked (#1086 R1-4, R1-5)", () => {
    expect(markdown("[the paper](https://doi.org/10.1/x)")).toEqual([
      { kind: "para", inlines: [{ kind: "link", children: [{ kind: "text", text: "the paper" }], title: null, href: "https://doi.org/10.1/x" }] },
    ]);
    expect(markdown("[x](javascript:alert(1))")[0]).not.toHaveProperty("inlines.0.href");
    const doi = "https://doi.org/10.1016/S0140-6736(20)30183-5";
    expect(markdown(`[paper](${doi}) after`)).toEqual([
      { kind: "para", inlines: [{ kind: "link", children: [{ kind: "text", text: "paper" }], title: null, href: doi }, { kind: "text", text: " after" }] },
    ]);
    expect(markdown("one\ntwo", { breaks: true })).toEqual([{ kind: "para", inlines: [{ kind: "text", text: "one\ntwo" }] }]);
    expect(markdown("one\ntwo")).toEqual([{ kind: "para", inlines: [{ kind: "text", text: "one two" }] }]);
  });
});
