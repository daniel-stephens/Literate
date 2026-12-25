// The Ink look's colours (H14-1c1): text on the frame and on the work area meets WCAG 2.1 AA
// contrast (4.5:1 for normal text), checked on the values in index.css.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(process.cwd(), "src/index.css"), "utf8"); // tests run from web/
const root = css.slice(css.indexOf(":root {"), css.indexOf("}", css.indexOf(":root {")));
const colours = Object.fromEntries([...root.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6});/g)].map((m) => [m[1], m[2]]));

/** Relative luminance of a `#rrggbb` colour (WCAG 2.1). */
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((at) => {
    const part = parseInt(hex.slice(at, at + 2), 16) / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(text: string, on: string): number {
  const [light, dark] = [luminance(colours[text]), luminance(colours[on])].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

describe("the Ink colours", () => {
  it.each([
    ["frame-text", "frame"],
    ["frame-soft", "frame"],
    ["frame-text", "frame-pill"],
    ["frame-quiet", "frame-2"],
    ["frame-quiet", "frame-hover"],
    ["frame-soft", "frame-2"],
    ["frame-done", "frame-2"],
    ["bright", "frame-2"],
    ["bright", "frame-here"],
    ["frame", "bright"],
    ["frame-soft", "frame-here"],
    ["frame-pill-text", "frame-pill"],
    ["frame-you-text", "frame-you"],
    ["frame-ok-text", "frame-ok"],
    ["frame-busy-text", "frame-busy"],
    ["frame-bad-text", "frame-bad"],
    ["white", "frame-done-fill"],
  ])("frame: %s on %s is readable", (text, on) => {
    expect(colours[text], text).toBeDefined();
    expect(colours[on], on).toBeDefined();
    expect(contrast(text, on)).toBeGreaterThanOrEqual(4.5);
  });

  it.each([
    ["ink", "paper"],
    ["ink", "sheet"],
    ["ink-soft", "paper"],
    ["ink-soft", "sheet"],
    ["ink-faint", "sheet"],
    ["ink-faint", "paper"],
    ["bad", "sheet"],
    ["accent", "sheet"],
    ["accent", "accent-soft"],
    ["ok", "ok-soft"],
    ["warn", "warn-soft"],
    ["bad", "bad-soft"],
  ])("work area: %s on %s is readable", (text, on) => {
    expect(colours[text], text).toBeDefined();
    expect(colours[on], on).toBeDefined();
    expect(contrast(text, on)).toBeGreaterThanOrEqual(4.5);
  });
});
