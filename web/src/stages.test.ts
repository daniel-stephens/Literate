import { describe, expect, it } from "vitest";
import type { ProjectStatus } from "./api";

import { aboutStage, approveLabel, nextStep, placeLabel, positionIn, stagesFor, stepLabel } from "./stages";

describe("stages a review type uses (H8-0)", () => {
  it("leaves appraisal out of a scoping review and keeps it in a systematic one", () => {
    const scoping = ["project", "scoping", "gather.upload", "gather.search", "gather.snowball", "filter", "review", "synthesis", "done"];
    const systematic = [...scoping.slice(0, 6), "filter.fulltext", "review", "appraisal", "synthesis", "done"];
    expect(stagesFor(scoping).map((s) => s.id)).not.toContain("appraisal");
    expect(stagesFor(undefined).map((s) => s.id)).not.toContain("appraisal");
    expect(stagesFor(systematic).map((s) => s.id)).toEqual([
      "project", "scoping", "gather", "filter", "review", "appraisal", "synthesis",
    ]);
    expect(positionIn(stagesFor(scoping), "synthesis")).toBe(5);
    expect(positionIn(stagesFor(systematic), "filter.fulltext")).toBe(3);
    expect(positionIn(stagesFor(systematic), "done")).toBe(7);
    expect(stepLabel("filter.fulltext", systematic)).toBe("Full text");
    expect(stepLabel("filter", systematic)).toBe("Title & abstract");
    expect(stepLabel("filter", scoping)).toBeUndefined();
    expect(stepLabel("gather.upload", scoping)).toBe("Upload");
  });
});

describe("the appraisal stage's notes (H8-5b)", () => {
  const at = (state: ProjectStatus["status"]) =>
    ({ slug: "s", name: "s", checkpoint: "appraisal", status: state, done: false }) as ProjectStatus;

  it("says what to do at each status", () => {
    expect(nextStep(at("awaiting_review"))).toMatchObject({ title: "Check the judgements, then decide", tone: "you" });
    expect(nextStep(at("drafting")).tone).toBe("agent");
    expect(nextStep(at("failed")).tone).toBe("problem");
    expect(nextStep(at("not_started")).title).toBe("Appraise each included study");
  });

  it("describes appraisal when it comes later", () => {
    expect(aboutStage("appraisal", "review").body).toMatch(/published checklist/);
  });
});

describe("the next step at full text (H8-3)", () => {
  it("speaks of reports and PDFs, not of calibration", async () => {
    const { nextStep } = await import("./stages");
    const at = (status: string) =>
      nextStep({ checkpoint: "filter.fulltext", status, done: false } as unknown as Parameters<typeof nextStep>[0]);
    expect(at("awaiting_review").title).toBe("Settle every report, then approve");
    expect(at("failed").body).toMatch(/waits for its PDF/);
    expect(at("not_started").body).not.toMatch(/calibration/);
  });
});

describe("the approve button (H9-3b)", () => {
  it("names every checkpoint a person approves in words, never by its id", () => {
    expect(approveLabel("filter")).toBe("Approve the screening");
    expect(approveLabel("filter.fulltext")).toBe("Approve the full-text screening");
    for (const checkpoint of ["gather.upload", "filter", "filter.fulltext", "review", "appraisal", "synthesis"]) {
      expect(approveLabel(checkpoint)).not.toBe(`Approve ${checkpoint}`);
    }
  });
});

describe("placeLabel (#900)", () => {
  it("says where a review is in the stage bar's and the status words", () => {
    expect(placeLabel("scoping", "awaiting_review")).toBe("Scoping · waiting for you");
    expect(placeLabel("gather.upload", "not_started")).toBe("Gather: upload · not started");
    expect(placeLabel("filter", "drafting")).toBe("Filter · agent drafting");
    expect(placeLabel("done", "approved")).toBe("Complete");
  });

  it("names both screening phases in a review that has two", () => {
    const two = ["scoping", "filter", "filter.fulltext", "review"];
    expect(placeLabel("filter", "awaiting_review", two)).toBe("Filter: title & abstract · waiting for you");
    expect(placeLabel("filter.fulltext", "sent_back", two)).toBe("Filter: full text · sent back");
  });
});
