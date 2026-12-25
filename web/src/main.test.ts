// The order of the stylesheets (H14-2d0, #736): index.css is imported before anything else, so the
// page-wide rules come first in the bundle and a component's own stylesheet wins over them.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const source = readFileSync(resolve(process.cwd(), "src/main.tsx"), "utf8"); // tests run from web/

describe("main.tsx", () => {
  it("imports index.css before any other module", () => {
    const imports = [...source.matchAll(/^import\s+(?:[^"']*from\s+)?["']([^"']+)["'];/gm)].map((m) => m[1]);
    expect(imports.length).toBeGreaterThan(1);
    expect(imports[0]).toBe("./index.css");
  });

  it("has the dialog's rules in the component's stylesheet, not in index.css", () => {
    const page = readFileSync(resolve(process.cwd(), "src/index.css"), "utf8");
    const dialog = readFileSync(resolve(process.cwd(), "src/components/Dialog.css"), "utf8");
    expect(page).not.toMatch(/^\.modal/m);
    expect(dialog).toMatch(/^\.modal-backdrop \{/m);
    expect(readFileSync(resolve(process.cwd(), "src/components/Dialog.tsx"), "utf8")).toContain('import "./Dialog.css";');
  });
});
