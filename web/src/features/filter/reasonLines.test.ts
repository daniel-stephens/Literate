import { describe, expect, it } from "vitest";
import { criterionLine, reasonLength, withCriteria } from "./reasonLines";

const TEXT: Record<string, string> = { E1: "Not in English", E2: "Not peer reviewed", I1: "About corpora" };
const text = (id: string) => TEXT[id] ?? null;

describe("withCriteria", () => {
  it("adds a ticked criterion's line and removes it when unticked", () => {
    const ticked = withCriteria("", [], ["E1"], text);
    expect(ticked).toBe("E1: Not in English.");
    expect(withCriteria(ticked, ["E1"], [], text)).toBe("");
  });

  it("keeps the person's words and adds lines in the order ticked", () => {
    let reason = withCriteria("Written in German.", [], ["E2"], text);
    reason = withCriteria(reason, ["E2"], ["E2", "E1"], text);
    expect(reason).toBe("Written in German.\nE2: Not peer reviewed.\nE1: Not in English.");
    expect(withCriteria(reason, ["E2", "E1"], ["E1"], text)).toBe("Written in German.\nE1: Not in English.");
  });

  it("leaves a criterion line the person edited", () => {
    const edited = "E1: Not in English, it is German";
    expect(withCriteria(edited, ["E1"], [], text)).toBe(edited);
  });

  it("adds several at once (choosing a decision ticks them) and never twice", () => {
    expect(withCriteria("", [], ["I1", "E1"], text)).toBe("I1: About corpora.\nE1: Not in English.");
    expect(withCriteria("E1: Not in English.", [], ["E1"], text)).toBe("E1: Not in English.");
  });

  it("keeps a criterion with line breaks on one line, so unticking still finds it", () => {
    const multi = (id: string) => (id === "E3" ? "Not in English\nor French\n" : null);
    expect(criterionLine("E3", "Ends well!")).toBe("E3: Ends well!");
    const ticked = withCriteria("Mine.", [], ["E3"], multi);
    expect(ticked).toBe("Mine.\nE3: Not in English or French.");
    expect(withCriteria(ticked, ["E3"], [], multi)).toBe("Mine.");
  });

  it("counts the length as the server does", () => {
    expect(reasonLength("  a \n\n b  ")).toBe(3);
  });

  it("uses the bare id when the criterion has no text", () => {
    expect(criterionLine("X9", null)).toBe("X9");
    expect(withCriteria("", [], ["X9"], text)).toBe("X9");
  });
});
