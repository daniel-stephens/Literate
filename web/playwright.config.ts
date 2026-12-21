import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig } from "@playwright/test";

// Browser tests of a whole review (`make e2e`): the real web UI against the real API, which runs
// on the fake runtime playing e2e/script.json, so no LLM and no network service is called.
//
// LITERATE_API is the one setting that says where the API is. Unset, the tests start
// `literate serve` themselves on a temporary projects folder; set, they use the server at that
// address (started with LITERATE_RUNTIME=fake and LITERATE_FAKE_SCRIPT=web/e2e/script.json).
const external = process.env.LITERATE_API;
const API = external ?? "http://127.0.0.1:18765";
const UI = "http://localhost:15273";
// a new folder per run, left in the temporary folder afterwards (the review a failed test made is
// worth reading); workers inherit the environment, so it is made once
process.env.LITERATE_E2E_PROJECTS ??= mkdtempSync(join(tmpdir(), "literate-e2e-"));
const projects = process.env.LITERATE_E2E_PROJECTS;

const api = {
  command: `"${resolve("../.venv/bin/literate")}" --projects-dir "${projects}" serve --port ${new URL(API).port}`,
  cwd: projects, // no .env there: no key reaches the server
  url: `${API}/config`,
  env: {
    LITERATE_RUNTIME: "fake",
    LITERATE_FAKE_SCRIPT: resolve("e2e/script.json"),
    LITERATE_SEARCH: "off",
    LITERATE_AUTO_APPROVE: "",
  },
  reuseExistingServer: false,
};
const ui = {
  command: `npx vite --port ${new URL(UI).port} --strictPort`,
  url: UI,
  env: { LITERATE_API: API },
  reuseExistingServer: false,
};

export default defineConfig({
  testDir: "e2e",
  testMatch: "*.e2e.ts", // not *.test.ts or *.spec.ts: those are vitest's
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  use: { baseURL: UI, browserName: "chromium", trace: "retain-on-failure" },
  webServer: external ? [ui] : [api, ui],
});
