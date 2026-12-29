// Journey 1 (H9-3): a scoping review from a new project to its downloads, as a person does it.
import { expect, test } from "@playwright/test";
import { expectNoSideways, approveProtocol, expectChatBeside, expectPlace, FIXTURES, stage, startReview } from "./steps";

test("a scoping review, from a new project to the downloads", async ({ page }) => {
  const title = await startReview(page, "Scoping");
  await approveProtocol(page);

  // Gather: upload three papers, approve the library
  const library = page.getByRole("region", { name: "Your library" });
  await library
    .getByRole("button", { name: "PDF files" })
    .setInputFiles(["alpha.pdf", "beta.pdf", "gamma.pdf"].map((name) => FIXTURES + name));
  await expect(library.getByText("3 added", { exact: true })).toBeVisible();
  await expectPlace(page, "Gather papers", "gather.upload · awaiting review", "protocol v1", "3 papers");
  await expect(library.getByRole("row")).toHaveCount(4); // the header and three papers
  // the paper viewer is a modal panel with a frame in it (#762): Tab goes into the PDF, not past
  // it, and closing gives focus back to the paper that was opened
  const opened = library.locator("button.paper-link").first();
  // the fixtures have one page each: the viewer is told this paper has two, so a page can change
  await page.route(/\/api\/projects\/[^/]+\/papers\/[^/?]+$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...(await answer.json()), pages: 2 } });
  });
  await opened.click();
  const viewer = page.getByRole("dialog").filter({ has: page.getByRole("tab", { name: "PDF" }) });
  await viewer.getByLabel("Page").focus();
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("IFRAME");
  // a page number typed first replaces the frame: focus is in the new one, not lost or sent on (#813)
  await expect(viewer.getByText("of 2", { exact: true })).toBeVisible(); // the routed answer has come
  await viewer.getByLabel("Page").fill("2");
  await page.keyboard.press("Tab");
  await expect.poll(() => page.evaluate(() => document.activeElement?.tagName)).toBe("IFRAME");
  expect(await page.evaluate(() => (document.activeElement as HTMLIFrameElement).src)).toMatch(/#page=2$/);
  await page.unroute(/\/api\/projects\/[^/]+\/papers\/[^/?]+$/);
  await viewer.getByRole("button", { name: "Close" }).click();
  await expect(viewer).toHaveCount(0);
  await expect(opened).toBeFocused();
  // what the library holds (H13-8): the counts, and the papers behind one
  const holds = page.getByRole("region", { name: "What the library holds" });
  await holds.getByRole("button", { name: "Show the counts" }).click();
  const uploaded = holds.getByRole("region", { name: "How found" }).getByRole("button", { name: "Uploaded: 3 papers" });
  // under the pointer the row stays light: the global button hover must not darken it
  await uploaded.hover();
  await expect(uploaded).toHaveCSS("background-color", "rgb(238, 241, 244)");
  await uploaded.click();
  await expect(uploaded).toHaveCSS("background-color", "rgb(238, 241, 244)"); // open, and hovered
  await expect(holds.getByRole("list", { name: "Papers: Uploaded" }).getByRole("listitem")).toHaveCount(3);
  await holds.getByRole("button", { name: "Hide the counts" }).click();
  await expect(page.getByText("Approves the library of 3 papers with your name")).toBeVisible();
  await page.getByRole("button", { name: "Next: screen the papers" }).click();

  // Next leads on to the Filter page (H9-1c); Gather is done, and from it Go to Filter comes back
  await expectPlace(page, "Filter papers", "filter · not started", "protocol v1", "3 papers");
  await expect(stage(page, "Gather")).toContainText("Done");
  await stage(page, "Gather").click();
  await expect(page.getByText("The library of 3 papers was approved and went on to screening.")).toBeVisible();
  await page.getByRole("button", { name: "Go to Filter" }).click();

  // Filter: label the calibration papers, run the agent, approve the screening
  await expectPlace(page, "Filter papers", "filter · not started", "protocol v1", "3 papers");
  const screening = page.getByRole("region", { name: "Screening progress" });
  await expect(screening).toContainText("0 of 3 labelled by you");
  // the bar at the top of the page: papers done and papers left (H13-3)
  const screened = page.getByRole("progressbar", { name: "Papers screened" });
  await expect(screened).toHaveAttribute("aria-valuetext", "0 of 3 papers screened · 3 left");
  await expect(page.getByRole("button", { name: "Run the filter agent" })).toBeDisabled();
  for (const [paper, decision, reason] of [
    [/^Alpha/, "Include", "Evaluates an LLM."],
    [/^Beta/, "Include", "Evaluates an LLM."],
    [/^Gamma/, "Exclude", "Not about LLMs."],
  ] as const) {
    await expect(page.getByRole("heading", { name: paper, level: 2 })).toBeVisible();
    await page.getByRole("radio", { name: decision }).check();
    await page.getByRole("textbox", { name: "Reason" }).fill(reason);
    await page.getByRole("button", { name: "Save decision" }).click();
  }
  await expect(screening).toContainText(/2 include\s*1 exclude\s*0 unsure$/);
  await expect(screened).toHaveAttribute("aria-valuetext", "All 3 papers screened");
  await page.getByRole("button", { name: "Run the filter agent" }).click();
  await expectPlace(page, "Filter papers", "filter · awaiting review");
  // the chat starts hidden on Filter, which needs the width; one click opens it as a column
  await expect(page.getByRole("complementary", { name: "Project chat" })).toHaveCount(0);
  await page.getByRole("button", { name: /^Open chat/ }).click();
  await expectChatBeside(page); // the agent panel is a column of the frame here too, and can be hidden
  await expect(screening).toContainText("3 of 3 labelled by you");
  await expect(screening).toContainText("3 of 3 papers screened");
  await expect(screening).toContainText("the agent agreed with you on 100% of 3 papers");
  await expect(page.getByRole("button", { name: "Include 2" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Exclude 1" })).toBeVisible();
  await expect(page.getByText("Ready to approve.")).toBeVisible();
  await page.getByRole("button", { name: "Approve the screening" }).click();

  // Review: the agent answers, the person checks every answer, approve
  await expectPlace(page, "Review papers", "review · not started", "protocol v1", "3 papers");
  // the protocol page (H13-7b): the version in force and what was recorded under it
  // the link is in the dark band's own text colour, not the browser's blue
  await expect(page.getByRole("link", { name: "protocol v1" })).toHaveCSS("color", "rgb(169, 188, 203)");
  await page.getByRole("link", { name: "protocol v1" }).click();
  await expect(page.getByRole("heading", { name: "Protocol", level: 1 })).toBeVisible();
  const inForce = page.getByRole("region", { name: "Version 1" });
  await expect(inForce).toContainText("In force");
  await expect(inForce).toContainText("Title and abstract decisions: 3 by the agent, 3 by people");
  await inForce.getByRole("button", { name: "Read this version" }).click();
  await expect(inForce.getByRole("article")).toBeVisible();
  // the page is its own scrolling area (the app's body does not scroll): in a short window the
  // end of the document can be reached
  const whole = page.viewportSize();
  await page.setViewportSize({ width: whole?.width ?? 1280, height: 420 });
  const sheet = page.getByRole("main");
  expect(await sheet.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  await sheet.evaluate((el) => el.scrollTo(0, el.scrollHeight));
  expect(await sheet.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  await expect(inForce.getByRole("button", { name: "Hide this version" })).not.toBeInViewport();
  await page.setViewportSize(whole ?? { width: 1280, height: 720 });
  await page.getByRole("link", { name: "Back to the review" }).click();
  await expectPlace(page, "Review papers", "review · not started", "protocol v1", "3 papers");
  await expect(stage(page, "Filter")).toContainText("Done");
  const progress = page.getByRole("region", { name: "Review progress" });
  await expect(progress).toContainText("0 of 2 included papers answered");
  const answered = page.getByRole("progressbar", { name: "Papers answered" });
  await expect(answered).toHaveAttribute("aria-valuetext", "0 of 2 papers answered · 2 left");
  await page.getByRole("button", { name: "Run the review agent" }).click();
  await expectPlace(page, "Review papers", "review · awaiting review");
  await expect(progress).toContainText("2 of 2 included papers answered");
  await expect(answered).toHaveAttribute("aria-valuetext", "All 2 papers answered");
  // beside the agent panel the paper and its answers stack: neither pane is squeezed into a sliver
  const panes = page.locator(".workspace-panes > *");
  await expect(panes).toHaveCount(2);
  // measured in one go: the page may still settle, and two readings could straddle a move
  const [paper, answers] = await panes.evaluateAll((both) => both.map((el) => el.getBoundingClientRect().toJSON() as DOMRect));
  expect(answers.y).toBeGreaterThanOrEqual(paper.y + paper.height);
  expect(paper.width).toBeGreaterThan(400);
  // both papers are calibration papers nobody has answered: the chat does not discuss them (H5-12b)
  const chat = page.getByRole("complementary", { name: "Project chat" });
  await expect(chat.getByText("I can talk about this paper once you've answered it.")).toBeVisible();
  await expect(chat.locator(".chat-paper")).toHaveCount(0);
  await expect(progress).toContainText(/2 exact\s*0 close match\s*0 wrong page\s*0 not found\s*2 not reported\s*0 checked/);
  await expect(page.getByText("2 calibration papers not answered by the agent or not checked by you")).toBeVisible();
  await expect(progress).toContainText("2 calibration papers need your check"); // the step says so too (#940)
  // with the chat away there is room for the list of papers beside the paper and its answers (#1013)
  const list = page.getByRole("region", { name: "Paper list" });
  await expect(list).toBeHidden();
  await chat.getByRole("button", { name: "Hide chat" }).click();
  await expect(list.getByRole("button")).toHaveText([/^Alpha.*Calibration · answer first$/, /^Beta.*Calibration · answer first$/]);
  await expect(page.getByRole("combobox", { name: "Paper" })).toBeHidden();
  const columns = [(await list.boundingBox())!, (await panes.nth(0).boundingBox())!, (await panes.nth(1).boundingBox())!];
  expect(columns[1].x).toBeGreaterThanOrEqual(columns[0].x + columns[0].width);
  expect(columns[2].x).toBeGreaterThanOrEqual(columns[1].x + columns[1].width);
  await expectNoSideways(page);
  for (const paper of [/^Alpha/, /^Beta/, /^Alpha/]) {
    await list.getByRole("button", { name: paper }).click();
    await expect(page.getByRole("heading", { name: paper, level: 3 })).toBeVisible();
  }
  await page.getByRole("button", { name: "Go to the next" }).click();
  await expect(page.getByRole("button", { name: /^Q2 / })).toBeFocused();
  await expect(page.getByRole("button", { name: /^Q2 / })).toBeInViewport();
  await page.getByRole("button", { name: /^Open chat/ }).click();
  // the summary table over the whole window (H9-1c): it really fills it, and Esc leaves it
  await page.getByRole("button", { name: "Summary table" }).click();
  await page.getByRole("button", { name: "Full screen" }).click();
  const table = page.getByRole("region", { name: "Answers" });
  const box = await table.boundingBox();
  const window = page.viewportSize();
  expect(box).toEqual({ x: 0, y: 0, width: window?.width, height: window?.height });
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Full screen" })).toBeVisible();
  await page.getByRole("button", { name: "Paper by paper" }).click();
  for (const paper of [/^Alpha/, /^Beta/]) {
    await expect(page.getByRole("heading", { name: paper, level: 3 })).toBeVisible();
    for (const id of ["Q1", "Q2"]) {
      const question = page
        .getByRole("listitem")
        .filter({ has: page.getByRole("button", { name: new RegExp(`^${id} `) }) });
      await question.getByRole("button", { name: "Show the agent's answer" }).click();
      await question.getByRole("button", { name: "Accept" }).click();
      await expect(question.getByText("Checked by dana")).toBeVisible();
    }
    // answered: the chat names the paper on screen, and so follows the person to the next (H5-12)
    await expect(chat.locator(".chat-paper")).toHaveAttribute("title", paper);
    if (paper.source === "^Alpha") {
      await expect(page.getByText("“Alpha evaluates GPT-4 on long detective stories.” p. 1")).toBeVisible();
      await page.getByRole("button", { name: "Next →" }).click();
    }
  }
  await expect(progress).toContainText("4 checked by people");
  await expect(progress).toContainText("No checks due");
  await expect(page.getByText("Ready to approve.")).toBeVisible();
  await page.getByRole("button", { name: "Approve the review" }).click();

  // Synthesis: the report, sign-off, the downloads
  await expectPlace(page, "Synthesis", "synthesis · not started", "protocol v1", "3 papers");
  await expect(stage(page, "Review")).toContainText("Done");
  await page.getByRole("button", { name: "Write the report" }).click();
  await expectPlace(page, "Synthesis", "synthesis · awaiting review");
  const report = page.getByRole("article", { name: "Report v1" });
  await expect(report.getByRole("heading", { name: `${title}: literature review report` })).toBeVisible();
  await expect(report).toContainText("3 uploaded");
  await expect(report).toContainText("Papers screened: 3. Papers included: 2.");
  await expect(report).toContainText("Two benchmarks test LLMs on long documents.");
  await expect(report.getByRole("heading", { name: "RQ1. Which benchmarks are used?" })).toBeVisible();
  await expect(report.getByRole("heading", { name: "References (2)" })).toBeVisible();
  // a citation's evidence opens above the report beside the agent panel, and the report keeps its width
  const before = (await report.boundingBox())!.width;
  await report.getByRole("heading", { name: "RQ1. Which benchmarks are used?" }).click(); // open the section
  await report.locator("details[open] button.cite").first().click();
  const evidence = page.getByRole("complementary", { name: /^Evidence from / });
  await expect(evidence).toBeVisible();
  const [text, aside] = [(await report.boundingBox())!, (await evidence.boundingBox())!];
  expect(text.width).toBeGreaterThanOrEqual(Math.min(before, 400));
  expect(Math.abs(aside.x - text.x)).toBeLessThan(40); // stacked in one column, not side by side
  await evidence.getByRole("button", { name: /close/i }).click();
  await expect(evidence).toHaveCount(0);
  // from further down the report, in a short window: the evidence opens in view, and the citation
  // it was opened from is still on screen
  await report.getByRole("heading", { name: "References (2)" }).click(); // a longer page
  const size = page.viewportSize()!;
  await page.setViewportSize({ width: size.width, height: 560 });
  const last = report.locator("details[open] button.cite").last();
  await last.evaluate((el) => el.scrollIntoView({ block: "center" })); // clear of the decision bar
  const scrolled = await page.locator(".stage-scroll").evaluate((el) => el.scrollTop);
  expect(scrolled).toBeGreaterThan(260); // further than the evidence panel is tall: it cannot be in view by luck
  await last.click();
  await expect(evidence).toBeInViewport({ ratio: 0.9 });
  await expect(last).toBeInViewport();
  await evidence.getByRole("button", { name: /close/i }).click();
  // a citation at the very top of the view is brought clear of the panel, not left under it (#726)
  const early = report.locator("details[open] button.cite").first(); // enough report below it to reach the top
  await early.evaluate((el) => el.scrollIntoView({ block: "start" }));
  const [scroller, start] = [(await page.locator(".stage-scroll").boundingBox())!, (await early.boundingBox())!];
  expect(start.y - scroller.y).toBeLessThan(0.45 * 560); // it starts where the panel will be
  await early.click();
  await expect(evidence).toBeInViewport({ ratio: 0.9 });
  await expect(early).toBeInViewport({ ratio: 1 });
  const [over, pressed] = [(await evidence.boundingBox())!, (await early.boundingBox())!];
  expect(pressed.y).toBeGreaterThanOrEqual(over.y + over.height - 1);
  await evidence.getByRole("button", { name: /close/i }).click();
  await page.setViewportSize(size);
  await page.getByRole("button", { name: "Approve the report" }).click();
  await expectPlace(page, "Review complete", "done · approved", "protocol v1", "3 papers");
  await expect(stage(page, "Synthesis")).toContainText("Done");
  const downloads = page.getByRole("region", { name: "Downloads" });
  for (const file of [
    "report.md",
    "prisma.json",
    "prisma.md",
    "references.bib",
    "papers.csv",
    "screening.csv",
    "charting.csv",
    "search_strategy.md",
    "prisma_scr_checklist.md",
    "methods.md",
    "availability.zip",
  ]) {
    await expect(downloads.getByRole("link", { name: file, exact: true })).toBeVisible();
  }
  await expect(downloads.getByRole("listitem")).toHaveCount(15);
});
