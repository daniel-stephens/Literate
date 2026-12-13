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
