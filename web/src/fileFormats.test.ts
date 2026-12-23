import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { bibtex, csv, fileKind, inlines, markdown, prettyJson } from "./fileFormats";

/** A file the real exporter wrote (`tests/export/test_viewer_fixtures.py` keeps it current). */
const fixture = (name: string) => readFileSync(`../tests/fixtures/viewer/${name}`, "utf-8");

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
});
