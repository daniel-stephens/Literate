// Only the rows near the view drawn in a long list (H14-3b): the library of a review with 3,000
// papers and a screening queue of 2,000, the server's answers made long with a route. The table draws a few dozen rows,
// scrolling draws the rows that come into view, and the page's height is that of the whole list.
import { expect, test } from "@playwright/test";
import { approveProtocol, FIXTURES, startReview } from "./steps";

// a request still being answered by a test's own route when the test ends is no failure
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

test("a library of 3,000 papers draws only the rows near the view", async ({ page }) => {
  await startReview(page, "Scoping", "Long library");
  await approveProtocol(page);
  const papers = Array.from({ length: 3000 }, (_, i) => ({
    id: `p-${i}`,
    title: `Paper ${String(i).padStart(4, "0")}`,
    year: 2020,
    pages: 10,
    has_pdf: true,
    has_text: true,
    source: "upload",
    found_via: "upload",
  }));
  await page.route(/\/api\/projects\/[^/]+\/papers$/, (route) => route.fulfill({ json: { papers } }));
  await page.reload();
  const library = page.getByRole("region", { name: "Your library" });
  const table = library.getByRole("table");
  const scroller = page.locator(".stage-scroll");
  // below the view no row is drawn; brought into view, the first rows are
  await expect(table.locator("tr[data-spacer]")).toHaveCount(1);
  await table.getByRole("columnheader", { name: "Title" }).scrollIntoViewIfNeeded();
  await expect(table.getByRole("button", { name: "Paper 0000" })).toBeVisible();
  const drawn = () => table.getByRole("button", { name: /^Paper \d{4}$/ }).count();
  expect(await drawn()).toBeLessThan(100);
  // the page scrolls as far as the whole list would reach
  expect(await scroller.evaluate((el) => el.scrollHeight)).toBeGreaterThan(3000 * 30);
  // halfway down, the rows there are drawn and the first ones are not
  await scroller.evaluate((el) => {
    const body = el.querySelector(".library-table tbody")!;
    el.scrollTop += body.getBoundingClientRect().top - el.getBoundingClientRect().top + body.getBoundingClientRect().height / 2;
  });
  await expect(table.getByRole("button", { name: "Paper 1500" })).toBeVisible();
  await expect(table.getByRole("button", { name: "Paper 0000" })).toHaveCount(0);
  expect(await drawn()).toBeLessThan(100);
});

test("a screening queue of 2,000 papers draws only the rows near its view, and follows its own scroll", async ({ page }) => {
  await startReview(page, "Scoping", "Long queue");
  await approveProtocol(page);
  const library = page.getByRole("region", { name: "Your library" });
  await library.getByRole("button", { name: "PDF files" }).setInputFiles([FIXTURES + "alpha.pdf"]);
  await expect(library.getByText("1 added", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Next: screen the papers" }).click();
  await expect(page.getByRole("heading", { name: "Filter papers", level: 1 })).toBeVisible();
  // the queue made long: 2,000 papers, each with the agent's decision
  const papers = Array.from({ length: 2000 }, (_, i) => ({ id: `p-${i}`, title: `Paper ${String(i).padStart(4, "0")}`, has_pdf: false }));
  const decisions = papers.map((p) => ({ paper_id: p.id, decision: "include", criterion: "I1", confidence: 0.9, reason: "fits", checks: [] }));
  await page.route(/\/api\/projects\/[^/]+\/papers$/, (route) => route.fulfill({ json: { papers } }));
  await page.route(/\/api\/projects\/[^/]+\/checkpoints\/filter$/, async (route) => {
    const answer = await route.fetch();
    const draft = await answer.json();
    await route.fulfill({
      response: answer,
      json: { ...draft, decisions, human_decisions: [], checks_due: [], calibration: { ...(draft.calibration ?? {}), sample: [], labelled: [], screened: papers.map((p) => p.id) } },
    });
  });
  await page.reload();
  const queue = page.getByRole("region", { name: "Papers" });
  await expect(queue.getByRole("button", { name: /^Paper 0000/ })).toBeVisible();
  const drawn = () => queue.getByRole("button", { name: /^Paper \d{4}/ }).count();
  expect(await drawn()).toBeLessThan(100);
  // the queue scrolls on its own: halfway down its rows are drawn, the first ones are not
  const list = queue.locator("ul.queue-list");
  await list.evaluate((el) => (el.scrollTop = el.scrollHeight / 2));
  await expect(queue.getByRole("button", { name: /^Paper 1000/ })).toBeVisible();
  await expect(queue.getByRole("button", { name: /^Paper 0050/ })).toHaveCount(0);
  // the paper open beside the queue (the first) stays drawn, so j, k and focus still have it
  await expect(queue.getByRole("button", { name: /^Paper 0000/ })).toHaveCount(1);
  expect(await drawn()).toBeLessThan(100);
});
