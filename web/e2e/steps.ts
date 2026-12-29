// Steps every journey shares: what a person does on the pages, by role and label.
// The synthesis and appraisal rules in script.json name paper ids (p-…). Ingest derives them from
// the fixture PDFs in web/e2e/fixtures, so editing a fixture changes them: update the rules to match.
import { expect, type Locator, type Page } from "@playwright/test";
import type { Status } from "../src/api";
import { placeLabel } from "../src/stages";

export const FIXTURES = new URL("./fixtures/", import.meta.url).pathname;

/** Wait until the scoping draft's job has ended, as the chat shows ("Drafting the protocol…" goes).
 * The job writes protocol v1 before it ends, and an approval sent while a job of the project is
 * still queued or running is refused (409, `api/context.py`), so a step that approves as soon as the
 * draft shows can lose that race (#950: ondemand.e2e.ts on main, run 52036313975). */
export async function draftJobEnded(chat: Locator): Promise<void> {
  await expect(chat.getByTestId("running")).toHaveCount(0);
}

/** The page's heading, and the line of facts under the header: "checkpoint · status",
 * "protocol vN", "N papers". The journeys name the place by its ids ("gather.upload · awaiting
 * review"), which the band says in words (`placeLabel`); the ids are the pill's title. */
export async function expectPlace(page: Page, heading: string, ...line: string[]): Promise<void> {
  await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible();
  const facts = page.getByRole("group", { name: "About this review" });
  for (const part of line) {
    const place = /^([a-z.]+) · (not started|drafting|awaiting review|approved|sent back|failed)$/.exec(part);
    if (place) {
      const status = place[2].replaceAll(" ", "_") as Status;
      const pill = facts.getByTestId("position");
      // a review with two screening phases names the first one too ("Filter: title & abstract")
      const words = [placeLabel(place[1], status), placeLabel(place[1], status, [place[1], "filter.fulltext"])];
      await expect(pill).toHaveText(new RegExp(`^(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})$`));
      await expect(pill).toHaveAttribute("title", `${place[1]} · ${status}`);
    } else {
      await expect(facts.getByText(part, { exact: true })).toBeVisible();
    }
  }
}

/** The agent panel is a column beside the work area, not over it (H14-1c2): its left edge is at
 * or right of the work area's right edge, and hiding it gives the work area the width. */
export async function expectChatBeside(page: Page): Promise<void> {
  const chat = page.getByRole("complementary", { name: "Project chat" });
  const work = page.locator(".stage-column");
  const beside = (await work.boundingBox())!;
  const panel = (await chat.boundingBox())!;
  expect(panel.x).toBeGreaterThanOrEqual(beside.x + beside.width);
  expect(panel.x + panel.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  // beside the panel the decision bar's note field is still wide enough to read its placeholder
  const note = page.getByRole("textbox", { name: "Note for the agent" });
  expect((await note.boundingBox())!.width).toBeGreaterThan(300);
  await chat.getByRole("button", { name: "Hide chat" }).click();
  await expect(chat).toHaveCount(0);
  expect((await work.boundingBox())!.width).toBeGreaterThan(beside.width + 200);
  await page.getByRole("button", { name: /^Open chat/ }).click();
  await expect(chat).toBeVisible();
  expect((await work.boundingBox())!.width).toBeCloseTo(beside.width, 0);
}

/** The stage's button in the navigation, whose text carries "Done" or "Now". */
export function stage(page: Page, name: string): Locator {
  return page.getByRole("navigation", { name: "Review stages" }).getByRole("button", { name });
}

/** Log in on the log-in page every visit without a session shows (H12-1), as ``user``. */
export async function logIn(page: Page, user = process.env.LITERATE_E2E_USER ?? "dana"): Promise<void> {
  const form = page.getByRole("form", { name: "Log in" });
  await form.getByRole("textbox", { name: "Username" }).fill(user);
  await form.getByLabel("Password").fill(process.env.LITERATE_E2E_PASSWORD ?? "");
  await form.getByRole("button", { name: "Log in" }).click();
  // in a narrow window Log out is behind the Menu button (#981)
  await expect(page.getByRole("button", { name: /^(Log out|Menu)$/ })).toBeVisible();
}

/** Create a review of ``type`` from the home page and approve its settings; ``journey`` names it
 * apart from another journey of the same type started in the same millisecond. */
export async function startReview(page: Page, type: "Scoping" | "Systematic", journey: string = type): Promise<string> {
  const title = `${journey} journey ${Date.now()}`; // a new project id on every run
  // the page may talk to the UI's own server only: no other host is ever reached
  await page.route((url) => url.hostname !== "localhost", (route) => route.abort());
  await page.goto("/");
  await logIn(page);
  await page.getByRole("textbox", { name: "Review title" }).fill(title);
  await page.getByRole("radio", { name: new RegExp(`^${type}`) }).check();
  await page.getByRole("button", { name: "Create" }).click();
  await expectPlace(page, "Project settings", "project · awaiting review", "protocol v0", "0 papers");
  await expect(page.getByRole("region", { name: "LLM connection" })).toContainText("Fake (tests)");
  await page.getByRole("button", { name: "Start scoping" }).click();
  await expectPlace(page, "Scoping", "scoping · not started", "protocol v0", "0 papers");
  await expect(stage(page, "Project")).toContainText("Done");
  return title;
}

/** Talk to the scoping agent, have it draft the protocol, check the draft and approve it. */
export async function approveProtocol(page: Page): Promise<void> {
  const chat = page.getByRole("complementary", { name: "Project chat" });
  await expect(chat.getByText("Tell the agent about your review.")).toBeVisible();
  // every control of the chat is inside the panel (the row wraps, it does not run past the edge),
  // and Hide chat sits on the heading's line
  const panel = (await chat.boundingBox())!;
  for (const name of ["Send", "Explore", "Draft the protocol", "Hide chat"]) {
    const at = (await chat.getByRole("button", { name, exact: true }).boundingBox())!;
    expect(at.x, name).toBeGreaterThanOrEqual(panel.x);
    expect(at.x + at.width, name).toBeLessThanOrEqual(panel.x + panel.width);
  }
  const heading = (await chat.getByRole("heading", { name: "Chat" }).boundingBox())!;
  const hide = (await chat.getByRole("button", { name: "Hide chat" }).boundingBox())!;
  expect(hide.y).toBeLessThan(heading.y + heading.height);
  // the chat opens itself with the agent's first question (H9-1d)
  await expect(chat.getByText("First: what will this review feed into, and who will read it?")).toBeVisible();
  await chat.getByRole("textbox", { name: "Message" }).fill("How are LLMs evaluated on long documents?");
  await chat.getByRole("button", { name: "Send" }).click();
  // the agent restates the answer and holds its question; the person's yes brings it (H9-1d)
  await expect(
    chat.getByText("A map of how LLMs are evaluated on long documents. Is that right?"),
  ).toBeVisible();
  await chat.getByRole("button", { name: "Yes, that's right" }).click();
  await expect(chat.getByText("Which years should the review cover?")).toBeVisible();
  await expect(chat.getByText("The years bound what is searched and screened.")).toBeVisible();
  await chat.getByRole("button", { name: "Draft the protocol" }).click();
  await expectPlace(page, "Scoping", "scoping · awaiting review");
  const protocol = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Protocol v1" }) });
  await expect(protocol.getByText("How are LLMs evaluated on long documents?", { exact: true })).toBeVisible();
  await expect(protocol.getByRole("heading", { name: "Research questions 1" })).toBeVisible();
  await expect(protocol.getByRole("heading", { name: "Questions to answer from each paper 2" })).toBeVisible();
  await expect(protocol.getByText("I1 Evaluates an LLM")).toBeVisible();
  await draftJobEnded(chat);
  await page.getByRole("button", { name: "Approve scoping" }).click();
  await expectPlace(page, "Gather papers", "gather.upload · not started", "protocol v1", "0 papers");
  await expect(stage(page, "Scoping")).toContainText("Done");
}

/** A phone's window: an iPhone's (#981). */
export const PHONE = { width: 390, height: 844 };

/** Nothing on the page is wider than the window, so it does not scroll sideways. */
export async function expectNoSideways(page: Page): Promise<void> {
  const wide = await page.evaluate(() =>
    [...document.querySelectorAll("html, body, #root, .app, .app > header, main, .stage-scroll")]
      .filter((el) => el.scrollWidth > el.clientWidth + 1)
      .map((el) => `${el.tagName}.${el.className} ${el.scrollWidth} > ${el.clientWidth}`),
  );
  expect(wide).toEqual([]);
}

/** The page as it is now also fits a phone; the window is put back afterwards. */
export async function expectFitsPhone(page: Page): Promise<void> {
  const before = page.viewportSize()!;
  await page.setViewportSize(PHONE);
  await expectNoSideways(page);
  await page.setViewportSize(before);
}
