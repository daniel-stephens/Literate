import { describe, expect, it } from "vitest";
import { blocks, evidenceLine, inlines, plainText, readReport } from "./reportView";

describe("inlines", () => {
  it("reads bold, italic and citation groups", () => {
    expect(inlines("**Theme**: text [k1; k2] and *note*")).toEqual([
      { kind: "strong", children: [{ kind: "text", text: "Theme" }] },
      { kind: "text", text: ": text " },
      { kind: "cite", keys: ["k1", "k2"] },
      { kind: "text", text: " and " },
      { kind: "em", children: [{ kind: "text", text: "note" }] },
    ]);
  });

  it("decodes entities and escapes, and leaves markup as text", () => {
    expect(plainText(inlines("&lt;script&gt;x&lt;/script&gt; &amp;lt; 1\\. \\# \\*a\\*"))).toBe("<script>x</script> &lt; 1. # *a*");
  });

  it("leaves brackets that are not a key group as text", () => {
    expect(inlines("see [two words] and [a; b c]")).toEqual([{ kind: "text", text: "see [two words] and [a; b c]" }]);
  });

  it("leaves an unclosed marker as text", () => {
    expect(plainText(inlines("2 * 3 = **6"))).toBe("2 * 3 = **6");
  });
});

describe("blocks", () => {
  it("reads headings, paragraphs and lists", () => {
    const out = blocks("# Title\n\nOne line\nnext line\n\n#### Themes\n\n- a\n- b\nafter");
    expect(out.map((b) => b.kind)).toEqual(["heading", "para", "heading", "list", "para"]);
    expect(out[0]).toMatchObject({ level: 1 });
    expect(out[1].kind === "para" && plainText(out[1].inlines)).toBe("One line next line");
    expect(out[3]).toMatchObject({ kind: "list", items: [[{ text: "a" }], [{ text: "b" }]] });
  });
});

describe("tables (#1034)", () => {
  const TABLE = [
    "*Ratings from certainty v1.*",
    "",
    "| Outcome | Finding | Certainty (adapted) |",
    "|---|---|---|",
    "| O1. Accuracy | Falls with length \\| depth [k1]; &lt;b&gt;x&lt;/b&gt; | Low (set by dana: one study) |",
    "| O2. Cost, in `tokens | Grows` | Very low |",
    "",
    "After.",
  ].join("\n");

  it("reads the summary of findings: its header, its rows, a | kept in its cell and a citation", () => {
    const out = blocks(TABLE);
    expect(out.map((b) => b.kind)).toEqual(["para", "table", "para"]);
    const table = out[1];
    if (table.kind !== "table") throw new Error("not a table");
    expect(table.head.map(plainText)).toEqual(["Outcome", "Finding", "Certainty (adapted)"]);
    expect(table.rows.map((row) => row.map(plainText))).toEqual([
      ["O1. Accuracy", "Falls with length | depth [k1]; <b>x</b>", "Low (set by dana: one study)"],
      ["O2. Cost, in `tokens", "Grows`", "Very low"],
    ]);
    expect(table.rows[0][1]).toContainEqual({ kind: "cite", keys: ["k1"] });
  });

  it("leaves a line with a | and no header line under it as text, and reads none in plain mode", () => {
    expect(blocks("| not a table |\nnext").map((b) => b.kind)).toEqual(["para"]);
    expect(blocks(TABLE, true).map((b) => b.kind)).toEqual(["para", "para", "para"]);
  });
});

describe("evidenceLine", () => {
  it("reads a found answer with its quote", () => {
    expect(evidenceLine('Q1: LongBench (p. 3: "We introduce LongBench"; quote check: exact; agent)')).toEqual({
      question: "Q1",
      answer: "LongBench",
      page: 3,
      quote: "We introduce LongBench",
      check: "exact",
      source: "agent",
      raw: null,
    });
  });

  it("undoes the escape render_report adds at the start of an answer or a quote, and no other", () => {
    const line = (answer: string, quote: string) => `Q1: ${answer} (p. 4: "${quote}"; quote check: exact; agent)`;
    expect(evidenceLine(line("\\-0.3 dB", "\\-0.3 dB drop in SNR"))).toMatchObject({ answer: "-0.3 dB", quote: "-0.3 dB drop in SNR" });
    expect(evidenceLine(line("1\\. LongBench", "2\\) the second"))).toMatchObject({ answer: "1. LongBench", quote: "2) the second" });
    expect(evidenceLine(line("3\\.14", "x"))).toMatchObject({ answer: "3\\.14" }); // _plain escapes a number only before a space
    expect(evidenceLine(line("\\# of tasks", "\\~50% \\- not \\-this"))).toMatchObject({ answer: "# of tasks", quote: "~50% \\- not \\-this" });
  });

  it("reads not reported, no answer, and keeps anything else as written", () => {
    expect(evidenceLine("Q2: not reported (person)")).toMatchObject({ question: "Q2", answer: null, source: "person" });
    expect(evidenceLine("Q3: no answer")).toMatchObject({ question: "Q3", answer: null, source: null });
    expect(evidenceLine("something else")).toMatchObject({ raw: "something else" });
  });
});

describe("readReport", () => {
  const REPORT = [
    "# R: literature review report",
    "",
    "## Overview",
    "",
    "Text [ka].",
    "",
    "## Evidence",
    "",
    "### [ka] Alpha paper",
    "",
    '- Q1: yes (p. 2: "quoted"; quote check: fuzzy; agent)',
    "- Q2: no answer",
    "",
    "## References",
    "",
    "- [ka] Smith (2024). Alpha paper.",
  ].join("\n");

  it("splits the body from the evidence and references, and reads each paper's evidence", () => {
    const report = readReport(REPORT);
    expect(report.body.map((b) => b.kind)).toEqual(["heading", "heading", "para"]);
    expect(report.appendix[0]).toMatchObject({ kind: "heading", level: 2 });
    expect(Object.keys(report.evidence)).toEqual(["ka"]);
    expect(report.evidence.ka.map((l) => l.question)).toEqual(["Q1", "Q2"]);
  });

  it("keeps quotes and answers in the evidence as written, with markup characters in them", () => {
    const report = readReport(
      ["# R", "", "## Evidence", "", "### [ka] Alpha", "", '- Q1: 41% \\_n **x** (p. 2: "accuracy* was *higher* than p&lt;0.05** [sic] \\{x\\}"; quote check: exact; agent)'].join("\n"),
    );
    expect(report.evidence.ka[0]).toMatchObject({
      answer: "41% \\_n **x**",
      quote: "accuracy* was *higher* than p<0.05** [sic] \\{x\\}",
      check: "exact",
    });
  });

  it("has no appendix when the report has no Evidence section", () => {
    expect(readReport("# R\n\nText.").appendix).toEqual([]);
  });
});
