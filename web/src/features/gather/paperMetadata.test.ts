import { describe, expect, it } from "vitest";
import type { Paper } from "../../api";
import { MOST, foundLabel, metadataGroups, paperCount, sourceLabel } from "./paperMetadata";

function paper(id: string, more: Partial<Paper> = {}): Paper {
  return { id, title: `Paper ${id}`, ...more };
}

const LIBRARY: Paper[] = [
  paper("a", { year: 2024, venue: "NeurIPS", authors: ["Ada Lovelace", "Alan Turing"], source: "upload", found_via: "upload" }),
  paper("b", { year: 2022, venue: " neurips ", authors: ["ada  lovelace"], source: "arxiv", found_via: "search:r-1" }),
  paper("c", { year: 2024, venue: "ACL", authors: [], source: "openalex", found_via: "snowball:a" }),
  paper("d", { venue: "", source: "scopus", found_via: "import:export.ris" }),
];

function group(id: string, papers: Paper[] = LIBRARY) {
  const found = metadataGroups(papers).find((g) => g.id === id);
  if (!found) throw new Error(`no group ${id}`);
  return found;
}

function counts(id: string, papers: Paper[] = LIBRARY): [string, number][] {
  return group(id, papers).values.map((value) => [value.label, value.papers.length]);
}

describe("the gathered papers' metadata (H13-8)", () => {
  it("lists the years in order, with papers of no year last", () => {
    expect(counts("year")).toEqual([
      ["2022", 1],
      ["2024", 2],
      ["Unknown", 1],
    ]);
    expect(group("year").values[1].papers.map((p) => p.id)).toEqual(["a", "c"]);
  });

  it("lists venues by count, folding case and spacing, with papers of no venue last", () => {
    expect(counts("venue")).toEqual([
      ["NeurIPS", 2], // "NeurIPS" and " neurips " are one venue, named as first written
      ["ACL", 1],
      ["Not recorded", 1],
    ]);
  });

  it("counts a paper once for each of its authors", () => {
    const authors = group("authors");
    expect(authors.once).toBe(false);
    expect(counts("authors")).toEqual([
      ["Ada Lovelace", 2],
      ["Alan Turing", 1],
      ["Not recorded", 2], // c has an empty list, d has none
    ]);
    // a name written twice on one paper is that paper once
    const twice = [paper("x", { authors: ["Ada Lovelace", "ADA LOVELACE"] })];
    expect(counts("authors", twice)).toEqual([["Ada Lovelace", 1]]);
  });

  it("names the source and how each paper was found in plain words", () => {
    expect(counts("source").sort()).toEqual(
      [
        ["OpenAlex", 1],
        ["Scopus", 1],
        ["Uploaded", 1],
        ["arXiv", 1],
      ].sort(),
    );
    expect(counts("found").sort()).toEqual(
      [
        ["Citation searching", 1],
        ["Database search", 1],
        ["Imported search results", 1],
        ["Uploaded", 1],
      ].sort(),
    );
    expect(sourceLabel(paper("x"))).toBe("Uploaded"); // a record with no source was uploaded
    expect(foundLabel(paper("x"))).toBe("Uploaded");
    expect(foundLabel(paper("x", { found_via: "somehow" }))).toBe("Other");
  });

  it("counts each paper once in every group but authors", () => {
    for (const id of ["year", "venue", "source", "found"]) {
      const found = group(id);
      expect(found.once).toBe(true);
      expect(found.values.reduce((sum, value) => sum + value.papers.length, 0)).toBe(LIBRARY.length);
    }
  });

  it("breaks ties by name and shows the most frequent venues and authors first", () => {
    const many = Array.from({ length: 12 }, (_, i) => paper(`p${i}`, { venue: `Venue ${String.fromCharCode(76 - i)}` }));
    const venue = group("venue", many);
    expect(venue.first).toBe(MOST);
    expect(venue.values.map((v) => v.label).slice(0, 3)).toEqual(["Venue A", "Venue B", "Venue C"]);
    expect(group("year", many).first).toBeNull();
  });

  it("has nothing to count in an empty library", () => {
    expect(metadataGroups([]).every((g) => g.values.length === 0)).toBe(true);
    expect([paperCount(1), paperCount(3)]).toEqual(["1 paper", "3 papers"]);
  });
});
