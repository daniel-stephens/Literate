import { describe, expect, it } from "vitest";

import { positionIn, stagesFor, stepLabel } from "./stages";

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
