import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig } from "@playwright/test";

// Browser tests of a whole review (`make e2e`): the real web UI against the Django server, which
// runs on the fake runtime playing e2e/script.json, so no LLM and no network service is called.
//
// LITERATE_API says where the API is. Unset, the tests start the server
// themselves with ../scripts/e2e_server.py: a new Postgres database, a Celery worker on Redis and
// uvicorn, as in production, on LITERATE_RUNTIME: "fake" with LITERATE_FAKE_SCRIPT; set, they use
// the Django server at that address (started with the same settings).
//
// LITERATE_UI is a server that serves the built web UI and the API itself, at one address: the
// built image (`make image-e2e`, H11-4). Set, nothing is started here: the journeys walk that
// server's own pages, not this checkout's.
const served = process.env.LITERATE_UI;
const external = served ?? process.env.LITERATE_API;
const API = external ?? "http://127.0.0.1:18765";
const UI = served ?? "http://localhost:15273";
// a new folder per run for the uploaded files, left in the temporary folder afterwards (with
// LITERATE_E2E_KEEP_DB=1 the database stays too); workers inherit the environment, so it is made once
process.env.LITERATE_E2E_PROJECTS ??= mkdtempSync(join(tmpdir(), "literate-e2e-"));
const projects = process.env.LITERATE_E2E_PROJECTS;

// the account the journeys log in as (H12-1): e2e_server.py creates it in the run's new database;
// a server at LITERATE_API needs the same user (`python -m literate_server adduser`)
process.env.LITERATE_E2E_USER ??= "dana";
process.env.LITERATE_E2E_SECOND_USER ??= "lee"; // a second person, same password (H12-3)
process.env.LITERATE_E2E_PASSWORD ??= "e2e-journeys-only-password";

const api = {
  command: `"${resolve("../.venv/bin/python")}" ../scripts/e2e_server.py --port ${new URL(API).port} --files "${join(projects, "files")}"`,
  url: `${API}/api/health`, // the one route open without a session
  timeout: 180_000, // the first run may start Postgres and Redis in Docker
  gracefulShutdown: { signal: "SIGTERM" as const, timeout: 20_000 }, // stop both, drop the database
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
  // the window is stated, not left to the default: the layout checks (the chat's buttons inside the
  // agent panel, the note field's width) are about a 1280px window, a common laptop width
  use: { baseURL: UI, browserName: "chromium", trace: "retain-on-failure", viewport: { width: 1280, height: 720 } },
  webServer: served ? [] : external ? [ui] : [api, ui],
});
