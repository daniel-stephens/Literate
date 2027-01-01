// Journey 2 (H9-3b): a systematic review from a new project to its PRISMA 2020 downloads, as a
// person does it: three uploaded PDFs and a database export (fixtures/ieee.ris, copied from
// tests/fixtures/exports), blind title/abstract and full-text screening with a second person
// adjudicating (a second account, logged in in its own browser context: H12-3), extraction,
// appraisal, the synthesis plan and certainty, then the downloads.
// The script rules it plays are told apart from the scoping journey's by its review question.
import { expect, test, type Browser, type Locator, type Page } from "@playwright/test";
import { draftJobEnded, expectFitsPhone, expectNoSideways, expectPlace, FIXTURES, logIn, PHONE, stage, startReview } from "./steps";

const SECOND = process.env.LITERATE_E2E_SECOND_USER ?? "lee";

const QUESTION = "How accurately do LLMs read long documents?";

/** The query help on Gather (#963): a query for each of two databases, revised on request, and one of
 * them taken to the import form. Nothing is run here, and the library can go on without it. */
async function searchQueries(page: Page, form: Locator): Promise<void> {
  const help = page.getByRole("region", { name: "Search queries" });
  await expect(help.getByRole("button", { name: "Draft the queries" })).toBeDisabled();
  for (const database of ["Scopus", "PubMed"]) await help.getByRole("checkbox", { name: database, exact: true }).check();
  await help.getByRole("button", { name: "Draft the queries" }).click();
  await expect(help.getByText("No query is run here", { exact: false })).toBeVisible();
  await expect(help.getByText('TITLE-ABS-KEY((LLM* OR "language model*") AND', { exact: false })).toBeVisible();
  await expect(help.getByText('"language model*"[tiab]', { exact: false })).toBeVisible();
  // a revision starts from the saved picks
  await help.getByText("Change the databases or ask for a revision").click();
  await expect(help.getByRole("checkbox", { name: "Scopus", exact: true })).toBeChecked();
  await help.getByRole("textbox", { name: "What should change (optional)" }).fill("Add foundation models.");
  await help.getByRole("button", { name: "Revise the queries" }).click();
  await expect(help.getByText('"language model*" OR "foundation model*"', { exact: false })).toBeVisible();
  // the person's own words, saved without running anything
  await help.getByRole("button", { name: "Edit the PubMed query" }).click();
  await help.getByRole("textbox", { name: "PubMed query" }).fill('"foundation model*"[ti]');
  await help.getByRole("button", { name: "Save the changes" }).click();
  await expect(help.getByText('"foundation model*"[ti]', { exact: true })).toBeVisible();
  await expect(help.getByText("Edited by dana.")).toBeVisible();
  await help.getByRole("button", { name: /^Import results of the .*Scopus/ }).click();
  await expect(form.getByRole("textbox", { name: "Source" })).toHaveValue("Scopus");
  await expect(form.getByRole("textbox", { name: "Query, exactly as run" })).toHaveValue(/foundation model/);
  await expect(page.getByRole("button", { name: "Next: screen the papers" })).toBeEnabled();
}

/** A list of terms and their definitions as ``{term: definition}``. */
async function terms(list: Locator): Promise<Record<string, string>> {
  const keys = await list.getByRole("term").allInnerTexts();
  const values = await list.getByRole("definition").allInnerTexts();
  return Object.fromEntries(keys.map((key, n) => [key, values[n]]));
}

/** The text of the download called ``name``, fetched from its link as the browser would. */
async function download(page: Page, name: string): Promise<string> {
  const link = page.getByRole("region", { name: "Downloads" }).getByRole("link", { name, exact: true });
  const response = await page.request.get((await link.getAttribute("href")) ?? "");
  expect(response.ok()).toBe(true);
  return response.text();
}

/** The sum of every number ``pattern``'s first group finds in ``text``; it must find one. */
function sum(pattern: RegExp, text: string): number {
  const found = [...text.matchAll(new RegExp(pattern, "g"))];
  expect(found.length, String(pattern)).toBeGreaterThan(0);
  return found.reduce((n, match) => n + Number(match[1]), 0);
}

/** One person's decision on the selected paper, in the region "Your decision". */
async function decide(page: Page, decision: string, reason: string, other = false): Promise<void> {
  const mine = page.getByRole("region", { name: "Your decision" });
  await mine.getByRole("radio", { name: decision }).click();
  if (other) await mine.getByRole("radio", { name: /^Other/ }).check();
  await mine.getByRole("textbox", { name: other ? "The reason, in words" : "Reason" }).fill(reason);
  await mine.getByRole("button", { name: "Save decision" }).click();
}

/** The owner adds the second person to the open review as a reviewer (H12-2b). */
async function addSecondPerson(page: Page): Promise<void> {
  const toggle = page.getByRole("button", { name: "Members" });
  await toggle.click();
  const panel = page.getByRole("region", { name: "People on this review" });
  await panel.getByLabel("Person").selectOption(SECOND);
  // the role to add with is Reviewer unless another is chosen
  await panel.getByRole("button", { name: "Add" }).click();
  await expect(panel.getByRole("cell", { name: SECOND, exact: true })).toBeVisible();
  await toggle.click();
}

/** The second person, logged in in a browser context of their own, at the review ``slug``. */
async function secondPerson(browser: Browser, slug: string): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await page.route((url) => url.hostname !== "localhost", (route) => route.abort());
  await page.goto(`/#${encodeURIComponent(slug)}`);
  await logIn(page, SECOND);
  // an old link (from before H14-1) opens its review at the review's address
  await expect(page).toHaveURL(new RegExp(`/reviews/${encodeURIComponent(slug)}$`));
  return page;
}

/** The second person settles the disagreement on ``paper`` with an exclusion, as themselves: no
 * name is typed, the server records the logged-in account (H12-3). */
async function settle(second: Page, paper: RegExp, reason: string, other = false): Promise<void> {
  await second.reload();
  const form = second.getByRole("region", { name: "Disagreements" }).getByRole("form", { name: paper });
  await expect(form).toContainText(`Settled as ${SECOND}.`);
  await form.getByRole("radio", { name: "Exclude" }).check();
  if (other) await form.getByRole("radio", { name: /^Other/ }).check();
  await form.getByRole("textbox", { name: "Reason" }).fill(reason);
  await form.getByRole("button", { name: "Settle" }).click();
}

test("a systematic review, from a new project to the PRISMA 2020 downloads", async ({ page, browser }) => {
  test.setTimeout(180_000); // the longest journey: 1.3 to 1.7 minutes on a busy laptop, and once past the usual 2
  const title = await startReview(page, "Systematic");
  const slug = decodeURIComponent(new URL(page.url()).pathname.split("/")[2]); // /reviews/<slug>/…
  await addSecondPerson(page);
  const second = await secondPerson(browser, slug);

  // Scoping: the interview, then a protocol with an outcome, approved
  const chat = page.getByRole("complementary", { name: "Project chat" });
  await expect(chat.getByText("Tell the agent about your review.")).toBeVisible();
  await chat.getByRole("textbox", { name: "Message" }).fill(QUESTION);
  await chat.getByRole("button", { name: "Send" }).click();
  // the agent restates the answer and holds its question; the person's yes brings it (H9-1d)
  await expect(
    chat.getByText("A map of how LLMs are evaluated on long documents. Is that right?"),
  ).toBeVisible();
  await chat.getByRole("button", { name: "Yes, that's right" }).click();
  await expect(chat.getByText("Which years should the review cover?")).toBeVisible();
  await expect(chat.getByText("The years bound what is searched and screened.")).toBeVisible();
  await chat.getByRole("button", { name: "Draft the protocol" }).click();
  await expectPlace(page, "Scoping", "scoping · awaiting review", "protocol v0", "0 papers");
  const protocol = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Protocol v1" }) });
  await expect(protocol.getByText(QUESTION, { exact: true })).toBeVisible();
  await expect(protocol.getByRole("heading", { name: "Questions to answer from each paper 2" })).toBeVisible();
  await expect(protocol.getByText("— An effectiveness question.")).toBeVisible();
  await draftJobEnded(chat);
  await page.getByRole("button", { name: "Approve scoping" }).click();

  // Gather: three PDFs and a database export of three records
  await expectPlace(page, "Gather papers", "gather.upload · not started", "protocol v1", "0 papers");
  await expect(stage(page, "Scoping")).toContainText("Done");
  const library = page.getByRole("region", { name: "Your library" });
  await library
    .getByRole("button", { name: "PDF files" })
    .setInputFiles(["alpha.pdf", "beta.pdf", "gamma.pdf"].map((name) => FIXTURES + name));
  await expect(library.getByText("3 added", { exact: true })).toBeVisible();
  const form = page.getByRole("form", { name: "Import a database export" });
  await searchQueries(page, form);
  await form.getByRole("button", { name: "Export file" }).setInputFiles(FIXTURES + "ieee.ris");
  await form.getByRole("textbox", { name: "Source" }).fill("IEEE Xplore");
  await form.getByRole("textbox", { name: "Date of the search" }).fill("2026-12-01");
  await form.getByRole("textbox", { name: "Query, exactly as run" }).fill('"large language model" AND "long document"');
  await form.getByRole("button", { name: "Import" }).click();
  await expect(page.getByRole("region", { name: "Database exports" }).getByRole("status")).toHaveText(
    "Imported ieee.ris: 3 records, 3 added to the library, 0 duplicates removed.",
  );
  await expectPlace(page, "Gather papers", "gather.upload · awaiting review", "protocol v1", "6 papers");
  await expect(library.getByRole("row")).toHaveCount(7); // the header and six papers
  await expect(library.getByText("No PDF", { exact: true })).toHaveCount(3);
  await expectFitsPhone(page);
  await page.getByRole("button", { name: "Next: screen the papers" }).click();
  await expect(stage(page, "Gather")).toContainText("Done");

  // Title and abstract: dana screens every paper blind, the agent independently; lee settles
  await stage(page, "Filter").click();
  await expectPlace(page, "Filter papers", "filter · not started", "protocol v1", "6 papers");
  const screening = page.getByRole("region", { name: "Screening progress" });
  await expect(screening).toContainText("0 of 6 labelled by you");
  const blind = page.getByRole("region", { name: "Disagreements" });
  await expect(blind).toContainText("6 papers without your blind decision. Approval waits for both.");
  const queue = page.getByRole("region", { name: "Papers" });
  for (const [paper, decision, reason] of [
    [/^A Testbed/, "Include", "May evaluate an LLM."],
    [/^Alpha/, "Include", "Evaluates an LLM."],
    [/^Beta/, "Include", "Evaluates an LLM."],
    [/^Gamma/, "Exclude", "Not about LLMs."],
    [/^Neural Ranking/, "Exclude", "A neural ranker, not an LLM."],
    [/^Screening prioritisation/, "Exclude", "Active learning, not an LLM."],
  ] as const) {
    await queue.getByRole("button", { name: paper }).click(); // the queue's order is not fixed
    await expect(page.getByRole("heading", { name: paper, level: 2 })).toBeVisible();
    await decide(page, decision, reason);
    await expect(page.getByText(`Recorded: ${decision.toLowerCase()}.`, { exact: false })).toBeVisible();
  }
  await expect(screening).toContainText("Not needed: people screened every paper");
  await page.getByRole("button", { name: "Run the filter agent" }).click();
  await expectPlace(page, "Filter papers", "filter · awaiting review", "protocol v1", "6 papers");
  await expect(screening).toContainText("6 of 6 papers screened");
  await expect(screening).toContainText(/3 include\s*3 exclude\s*0 unsure/);
  await expect.poll(() => terms(blind)).toMatchObject({ Agreement: "83% of 6 papers", "Cohen's κ": "0.67, substantial" });
  await expect(blind).toContainText("1 disagreement to settle. Approval waits for both.");
  await settle(second, /^Settle Neural Ranking/, "A neural ranker is not an LLM.");
  await page.reload();
  await expect(blind).toContainText(`Settled by ${SECOND}: ExcludeA neural ranker is not an LLM.`);
  await expect(blind).not.toContainText("disagreement to settle");
  await expectFitsPhone(page);
  await page.getByRole("button", { name: "Approve the screening" }).click();

  // Full text: one report has no PDF, dana decides the others blind, the agent reads them; lee settles
  await expectPlace(page, "Filter papers", "filter.fulltext · not started", "protocol v1", "6 papers");
  await expect(stage(page, "Filter")).toContainText("Full text");
  const fulltext = page.getByRole("region", { name: "Full-text counts" });
  await expect.poll(() => terms(fulltext)).toMatchObject({
    "Reports sought for retrieval": "3",
    "Reports not retrieved": "0",
    "Reports assessed for eligibility": "0",
  });
  await expect(queue.getByRole("button", { name: "Waiting for the PDF 1" })).toBeVisible();
  await queue.getByRole("button", { name: /^A Testbed/ }).click();
  const retrieval = page.getByRole("region", { name: "Retrieval" });
  await retrieval.getByRole("button", { name: "Mark not retrieved" }).click();
  await retrieval.getByRole("textbox", { name: "Why it could not be retrieved" }).fill("No copy in any library.");
  await retrieval.getByRole("button", { name: "Mark not retrieved" }).click();
  await expect(page.getByText("Marked not retrieved.")).toBeVisible();
  await queue.getByRole("button", { name: "All 3" }).click();
  await queue.getByRole("button", { name: /^Alpha/ }).click();
  await decide(page, "Include", "Reports the accuracy of an LLM.");
  await expect(page.getByText("Recorded: include.")).toBeVisible();
  await queue.getByRole("button", { name: /^Beta/ }).click();
  await decide(page, "Exclude", "Reports no accuracy figure.", true);
  await expect(page.getByText("Recorded: exclude.")).toBeVisible();
  await page.getByRole("button", { name: "Run the full-text agent" }).click();
  await expectPlace(page, "Filter papers", "filter.fulltext · awaiting review", "protocol v1", "6 papers");
  await expect.poll(() => terms(blind)).toMatchObject({ Agreement: "50% of 2 papers" });
  await expect(blind).toContainText("1 disagreement to settle. Approval waits for both.");
  await settle(second, /^Settle Beta/, "No accuracy figure is reported.", true);
  await page.reload();
  await expect(blind).toContainText(`Settled by ${SECOND}: Exclude`);
  await expect(blind).not.toContainText("disagreement to settle");
  const fulltextCounts = {
    "Reports sought for retrieval": "3",
    "Reports not retrieved": "1",
    "Reports assessed for eligibility": "2",
    "Excluded: other reason": "1",
    "Reports included": "1",
    "Studies included": "1",
  };
  await expect.poll(() => terms(fulltext)).toEqual(fulltextCounts);
  await expectFitsPhone(page);
  await page.getByRole("button", { name: "Approve the full-text screening" }).click();

  // Review: the agent answers the one included paper, dana checks every answer
  await expectPlace(page, "Review papers", "review · not started", "protocol v1", "6 papers");
  await expect(stage(page, "Filter")).toContainText("Done");
  const progress = page.getByRole("region", { name: "Review progress" });
  await expect(progress).toContainText("0 of 1 included paper answered");
  await page.getByRole("button", { name: "Run the review agent" }).click();
  await expectPlace(page, "Review papers", "review · awaiting review", "protocol v1", "6 papers");
  await expect(progress).toContainText("1 of 1 included paper answered");
  // the paper flow (#1021): the strip in the band opens the panel, a count opens its papers, and on
  // a phone the panel fills the screen
  await page.setViewportSize({ width: 1280, height: 800 });
  const flowStrip = page.getByRole("group", { name: "Papers at each step" });
  await expect(flowStrip).toContainText("1 included");
  await flowStrip.getByRole("button", { name: "Paper flow" }).click();
  const flowPanel = page.getByRole("dialog", { name: "Paper flow" });
  await flowPanel.getByRole("button", { name: "See the 1 paper: included: the final set" }).click();
  await expect(flowPanel.getByRole("region", { name: "The paper: included: the final set" })).toContainText("Alpha: detective stories");
  await page.setViewportSize(PHONE);
  expect((await flowPanel.boundingBox())!.width).toBe(PHONE.width);
  expect((await flowPanel.boundingBox())!.height).toBe(PHONE.height);
  // scrolled down to the chosen list, Close is still in reach (#1028 R1-4)
  await flowPanel.getByRole("region", { name: "The paper: included: the final set" }).scrollIntoViewIfNeeded();
  await expect(flowPanel.getByRole("button", { name: "Close" })).toBeInViewport({ ratio: 1 });
  await expectFitsPhone(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.keyboard.press("Escape");
  await expect(flowPanel).toHaveCount(0);
  // the work is on the first screen (#964): the paper, its first answer and what is left, unscrolled
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.getByText("Alpha evaluates GPT-4 on long detective stories.")).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("button", { name: /^Q1 / })).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("group", { name: "Your decision" })).toContainText("2 answers need your check");
  // what comes in fades in, except for a person who asked their system for less motion
  const animation = () => page.locator(".dock-left .readiness").evaluate((el) => getComputedStyle(el).animationName);
  expect(await animation()).toBe("settle");
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(await animation()).toBe("none");
  await page.emulateMedia({ reducedMotion: null });
  // on a phone the decision is one compact block at the end of the page (#981)
  await page.setViewportSize(PHONE);
  expect((await page.getByRole("group", { name: "Your decision" }).boundingBox())!.height).toBeLessThan(330);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expectFitsPhone(page);
  await expect(progress).toContainText(/1 exact\s*0 close match\s*0 wrong page\s*0 not found\s*1 not reported\s*0 checked/);
  for (const id of ["Q1", "Q2"]) {
    const question = page
      .getByRole("listitem")
      .filter({ has: page.getByRole("button", { name: new RegExp(`^${id} `) }) });
    await question.getByRole("button", { name: "Show the agent's answer" }).click();
    await question.getByRole("button", { name: "Accept" }).click();
    await expect(question.getByText("Checked by dana")).toBeVisible();
  }
  await expect(progress).toContainText("2 checked by people");
  await expect(page.getByText("Ready to approve.")).toBeVisible();
  await page.getByRole("button", { name: "Approve the review" }).click();

  // Appraisal: the agent judges the study on the systematic bundle's checklist, dana confirms
  await expectPlace(page, "Appraise the studies", "appraisal · not started", "protocol v1", "6 papers");
  await expect(stage(page, "Review")).toContainText("Done");
  const appraisal = page.getByRole("region", { name: "Appraisal progress" });
  await expect(appraisal).toContainText("0 of 1 included study appraised");
  await page.getByRole("button", { name: "Run the appraisal agent" }).click();
  await expectPlace(page, "Appraise the studies", "appraisal · awaiting review", "protocol v1", "6 papers");
  await expect(appraisal).toContainText("1 of 1 included study appraised");
  await expect(appraisal).toContainText("0 of 11 judgements confirmed or overridden");
  await expect(appraisal).toContainText(/0 failed quote checks\s*0 the agent could not judge\s*9 not reported\s*0 confirmed/);
  // the eleven criteria fit beside the judgement in hand, once the chat is out of the way (#1019)
  const inHand = page.getByRole("region", { name: "The judgement in hand" });
  await page.getByRole("button", { name: "Hide chat" }).click();
  await expect(inHand).toBeVisible();
  const grid = page.locator(".grid-scroll");
  expect(await grid.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
  await page.getByRole("button", { name: /^11 for / }).click();
  await expect(inHand).toContainText("Is the study of value for research or practice?");
  await inHand.getByRole("button", { name: "Show it in the paper" }).click();
  await page.getByRole("dialog", { name: /^11 for / }).getByRole("button", { name: "Close" }).click();
  // study by study (#1026): the study, its paper and its judgements in three columns
  await page.getByRole("button", { name: "Study by study" }).click();
  const mine = page.getByRole("region", { name: /^Judgements of / });
  const [studies, paper, beside] = await Promise.all(
    [page.getByRole("region", { name: "Study list" }), page.locator(".workspace-paper"), mine].map(async (column) => (await column.boundingBox())!),
  );
  expect(paper.x).toBeGreaterThanOrEqual(studies.x + studies.width);
  expect(beside.x).toBeGreaterThanOrEqual(paper.x + paper.width);
  await expect(mine.getByRole("listitem")).toHaveCount(11);
  await mine.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(appraisal).toContainText("1 of 11 judgements confirmed or overridden");
  await expect(mine.locator('.paper-question[aria-pressed="true"]')).toBeFocused();
  // the whole judgement is on screen: Confirm is not under the decision bar
  await page.getByRole("button", { name: "Go to the next" }).click();
  const confirm = (await mine.getByRole("button", { name: "Confirm", exact: true }).boundingBox())!;
  expect(confirm.y + confirm.height).toBeLessThan((await page.getByRole("group", { name: "Your decision" }).boundingBox())!.y);
  await expectFitsPhone(page);
  await page.getByRole("button", { name: "Table", exact: true }).click();
  await page.getByRole("button", { name: "Confirm all for this study" }).click();
  await expect(appraisal).toContainText("11 of 11 judgements confirmed or overridden");
  await expect(page.getByText("Ready to approve.")).toBeVisible();
  await expectFitsPhone(page);
  // the decision bar is drawn over the grid's sticky first column, not under it (#855): the
  // Approve button is what is at its own centre
  const approve = page.getByRole("button", { name: "Approve the appraisal" });
  // scroll so the study's sticky cell is behind the bar, where the screenshot showed it covering
  await page.locator(".stage-scroll").evaluate((scroller) => {
    const cell = scroller.querySelector(".answer-grid tbody .paper-col")!.getBoundingClientRect();
    const bar = scroller.querySelector(".dock")!.getBoundingClientRect();
    scroller.scrollTop += cell.top - bar.top - 4;
  });
  const at = (await approve.boundingBox())!;
  expect(
    await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest("button")?.textContent ?? null, [at.x + at.width / 2, at.y + at.height / 2]),
  ).toBe("Approve the appraisal");
  await approve.click();

  // Synthesis: the plan, approved before certainty is rated, then the report and sign-off
  await expectPlace(page, "Synthesis", "synthesis · not started", "protocol v1", "6 papers");
  await expect(stage(page, "Appraisal")).toContainText("Done");
  // the report comes first, but the plan holds it back: the page opens on the plan, and says so
  const parts = page.getByRole("tablist", { name: "Synthesis" });
  await parts.getByRole("tab", { name: "Report", exact: true }).click();
  await expect(page.getByRole("button", { name: "Write the report" })).toBeDisabled();
  await page.getByRole("button", { name: "Go to the plan" }).click();
  const plan = page.getByRole("region", { name: "Synthesis plan" });
  // the progress strip stays one row with a large review's counts (#1020): its next read, after the
  // plan's job, gets three-digit counts at every step
  const big = (n: number) => ({ count: n, ids: Array.from({ length: n }, (_, i) => `x-${i}`) });
  await page.route("**/api/projects/*/flow", (route) =>
    route.fulfill({
      json: {
        library: big(1248), duplicates_removed: 112,
        title_abstract: { screened: big(1248), excluded: big(1061), left: big(0) },
        full_text: { sought: big(187), not_retrieved: big(14), read: big(173), excluded: [{ reason: "E1", text: "No LLM", count: 54, ids: big(54).ids }], left: big(0) },
        included: big(119),
        review: { papers: 119, answered: big(119), checked: big(119), left_to_answer: big(0), left_to_check: big(0), checks: "all" },
        appraisal: { studies: 117, judged: big(117), confirmed: big(117), left_to_confirm: big(0), not_judged: big(0) },
        report: { version: 12, state: "awaiting_review" },
      },
    }),
  );
  await plan.getByRole("button", { name: "Draft the plan with the agent" }).click();
  await expect(plan.getByText("Plan v1, not approved yet.")).toBeVisible();
  const strip = page.getByRole("group", { name: "Papers at each step" });
  const band = page.getByRole("group", { name: "About this review" });
  for (const width of [1920, 1701, 1441, 1280, 1024, 700]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(strip.locator('[aria-current="step"]')).toBeVisible();
    await expect(strip.locator('[aria-current="step"]')).toHaveText("report v12 to check");
    // one row on a laptop: no taller than its minimum
    if (width > 1000) expect((await band.boundingBox())!.height, `the band at ${width}px`).toBeLessThan(48);
    // and at any width nothing runs past the band's right edge, nor the window's
    const box = (await band.boundingBox())!;
    const members = (await page.getByRole("button", { name: /^Members/ }).boundingBox())!;
    expect(members.x + members.width, `Members at ${width}px`).toBeLessThanOrEqual(box.x + box.width);
    await expectNoSideways(page);
    // the way into the panel is never clipped away (#1021)
    await expect(strip.getByRole("button", { name: "Paper flow" })).toBeInViewport({ ratio: 1 });
  }
  await page.setViewportSize(PHONE);
  await expect(strip.locator(".flow-short")).toHaveText("Report v12 to check");
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.unroute("**/api/projects/*/flow");
  await expect(plan.getByRole("heading", { name: "G1: Accuracy" })).toBeVisible();
  await plan.getByRole("button", { name: "Approve plan v1" }).click();
  await expect(plan.getByText(/^Plan v1, approved by dana on/)).toBeVisible();
  await parts.getByRole("tab", { name: "Certainty · to rate" }).click();
  const certainty = page.getByRole("region", { name: "Certainty (adapted from GRADE)" });
  await certainty.getByRole("button", { name: "Rate certainty with the agent" }).click();
  const o1 = certainty.getByRole("region", { name: "Certainty of Accuracy on long documents" });
  await expect(o1.getByRole("heading", { name: "O1: Accuracy on long documents Low" })).toBeVisible();
  await expect(o1.getByRole("row", { name: /^Starting level Low 1 of 1 studies are not randomized/ })).toBeVisible();
  await expect(parts.getByRole("tab", { name: "Certainty · rated" })).toBeVisible();
  await expectFitsPhone(page); // the four tabs, at their longest
  await parts.getByRole("tab", { name: "Report", exact: true }).click();
  await page.getByRole("button", { name: "Write the report" }).click();
  await expectPlace(page, "Synthesis", "synthesis · awaiting review", "protocol v1", "6 papers");
  await expect(parts.getByRole("tab", { name: "Report v1" })).toHaveAttribute("aria-selected", "true");
  const report = page.getByRole("article", { name: "Report v1" });
  await expect(report).toContainText(
    "Records identified: 3 from databases, 3 uploaded, 0 from citation searching; 0 duplicates removed, " +
      "6 records after duplicates removed. Papers screened: 6. Papers included: 1.",
  );
  await expect(report).toContainText("following synthesis plan v1, approved by dana");
  await expect(report.getByRole("heading", { name: /^Summary of findings/ })).toBeVisible();
  await expect(report.getByRole("heading", { name: "References (1)" })).toBeVisible();
  // the contents beside the report: a section opens at the top, and the list stays in view
  const contents = page.getByRole("navigation", { name: "In this report" });
  await page.setViewportSize({ width: 1280, height: 480 }); // short, so the section starts off screen
  const findings = report.locator("summary").filter({ hasText: /^Summary of findings/ });
  await expect(findings).not.toBeInViewport();
  await contents.getByRole("button", { name: /^Summary of findings/ }).click();
  await expect(findings).toBeInViewport({ ratio: 1 });
  expect(await page.locator(".stage-scroll").evaluate((el) => el.scrollTop)).toBeGreaterThan(100);
  await expect(contents).toBeInViewport();
  const table = report.getByRole("table");
  await expect(table.getByRole("row", { name: /^O1\. Accuracy on long documents One benchmark reports/ })).toBeVisible();
  await expect(report).not.toContainText("|---");
  await page.setViewportSize({ width: 1280, height: 800 });
  await expectFitsPhone(page); // the table scrolls in its own box
  // a citation's evidence takes the list's place at this width, and stands beside both on a wider one
  await contents.getByRole("button", { name: /^RQ1/ }).click();
  await report.locator("details[open] button.cite").first().click();
  const evidence = page.getByRole("complementary", { name: /^Evidence from / });
  await expect(evidence).toBeVisible();
  await expect(contents).toBeHidden();
  await page.setViewportSize({ width: 1536, height: 864 });
  await expect(contents).toBeVisible();
  await expectNoSideways(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await evidence.getByRole("button", { name: "Close" }).click();
  await expect(contents).toBeVisible();
  await expectFitsPhone(page);
  await page.getByRole("button", { name: "Approve the report" }).click();

  // Done: the downloads, among them the PRISMA 2020 flow and checklist, agree with the pages
  await expectPlace(page, "Review complete", "done · approved", "protocol v1", "6 papers");
  await expect(stage(page, "Synthesis")).toContainText("Done");
  const downloads = page.getByRole("region", { name: "Downloads" });
  for (const file of [
    "report.md",
    "prisma.json",
    "prisma.md",
    "prisma_2020_checklist.md",
    "prisma_2020_checklist.csv",
    "appraisal.csv",
    "fulltext_excluded.csv",
    "screening.csv",
    "search_strategy.md",
    "methods.md",
    "availability.zip",
  ]) {
    await expect(downloads.getByRole("link", { name: file, exact: true })).toBeVisible();
  }
  await expect(downloads.getByRole("listitem")).toHaveCount(15);

  // the numbers the pages showed: the import, the uploads, title/abstract and full text
  const shown = {
    databases: 3,
    uploaded: 3,
    screened: 6,
    excluded: 3,
    sought: Number(fulltextCounts["Reports sought for retrieval"]),
    notRetrieved: Number(fulltextCounts["Reports not retrieved"]),
    assessed: Number(fulltextCounts["Reports assessed for eligibility"]),
    other: Number(fulltextCounts["Excluded: other reason"]),
    reports: Number(fulltextCounts["Reports included"]),
    studies: Number(fulltextCounts["Studies included"]),
  };
  const prisma = JSON.parse(await download(page, "prisma.json"));
  expect(prisma.checklist).toBe("PRISMA 2020");
  const columns = [prisma.databases_and_registers, prisma.other_methods];
  const both = (key: string) => columns.reduce((n, column) => n + column[key], 0);
  expect({
    databases: prisma.records_from_databases,
    uploaded: prisma.records_uploaded,
    screened: both("records_screened"),
    excluded: both("records_excluded"),
    sought: both("reports_sought"),
    notRetrieved: both("reports_not_retrieved"),
    assessed: both("reports_assessed"),
    other: columns.reduce((n, column) => n + (column.reports_excluded_by_reason.other ?? 0), 0),
    reports: prisma.reports_of_included_studies,
    studies: prisma.studies_included,
  }).toEqual(shown);

  const flow = await download(page, "prisma.md");
  expect(flow).toMatch(/^# PRISMA 2020 flow/);
  expect({
    databases: sum(/Databases \(n = (\d+)\)/, flow),
    uploaded: sum(/Uploads \(n = (\d+)\)/, flow),
    screened: sum(/Records screened \(n = (\d+)\)/, flow),
    excluded: sum(/Records excluded \(n = (\d+)\)/, flow),
    sought: sum(/Reports sought for retrieval \(n = (\d+)\)/, flow),
    notRetrieved: sum(/Reports not retrieved \(n = (\d+)\)/, flow),
    assessed: sum(/Reports assessed for eligibility \(n = (\d+)\)/, flow),
    other: sum(/other: (\d+)/, flow),
    reports: sum(/Reports of included studies \(n = (\d+)\)/, flow),
    studies: sum(/Studies included in review \(n = (\d+)\)/, flow),
  }).toEqual(shown);

  const selection =
    `Records screened: ${shown.screened}; reports assessed: ${shown.assessed}; ` +
    `not retrieved: ${shown.notRetrieved}; studies included: ${shown.studies} in ${shown.reports} reports.`;
  const checklist = await download(page, "prisma_2020_checklist.md");
  expect(checklist).toMatch(/^# PRISMA 2020 checklist/);
  expect(checklist).toContain(`| 16a | Results | Study selection: flow | reported | ${selection} |`);
  expect(checklist).toContain(`Reports excluded at full text, by reason: other ${shown.other}.`);
  expect(checklist).toContain(
    `Title and abstract: 6 decisions by the agent, ${shown.screened} by people ` +
      `(${shown.screened} made blind to the agent's verdict), 1 adjudications. ` +
      `Full text: 2 decisions by the agent, ${shown.assessed} by people ` +
      `(${shown.assessed} made blind to the agent's verdict), 1 adjudications.`,
  );
  expect(await download(page, "prisma_2020_checklist.csv")).toContain(
    `16a,Results,Study selection: flow,reported,${selection},prisma.json; prisma.md`,
  );

  // on the home page the review's card has one segment per stage, seven here, all on one line
  await page.getByRole("link", { name: "All reviews" }).click();
  const segments = page.getByRole("link", { name: title, exact: true }).locator(".mini-rail > span");
  await expect(segments).toHaveCount(7);
  const tops = await segments.evaluateAll((spans) => spans.map((span) => Math.round(span.getBoundingClientRect().top)));
  expect(new Set(tops).size).toBe(1);
});
