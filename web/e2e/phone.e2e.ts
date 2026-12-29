// A phone (#981): 390 by 844, an iPhone's window. The owner's first look at the live site on one
// showed a header over a quarter of the screen and the New review form over the end of the list.
import { expect, test, type Locator, type Page } from "@playwright/test";
import { approveProtocol, logIn, startReview } from "./steps";

const PHONE = { width: 390, height: 844 };

async function box(part: Locator) {
  const found = await part.boundingBox();
  expect(found).not.toBeNull();
  return found!;
}

/** Nothing on the page is wider than the window, so it does not scroll sideways. */
async function expectNoSideways(page: Page): Promise<void> {
  const wide = await page.evaluate(() =>
    [...document.querySelectorAll("html, body, #root, .app, .app > header, main, .stage-scroll")]
      .filter((el) => el.scrollWidth > el.clientWidth + 1)
      .map((el) => `${el.tagName}.${el.className} ${el.scrollWidth} > ${el.clientWidth}`),
  );
  expect(wide).toEqual([]);
}

test("the home page on a phone: a one-line header with a Menu, and nothing over anything else", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto("/");
  await logIn(page);
  // a long username, and no review yet: the state of the owner's screenshots
  await page.route(/\/api\/auth\/me$/, async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...(await answer.json()), username: "researcher.with.a.long.name@example.org", admin: true } });
  });
  await page.route(/\/api\/projects$/, (route) => route.fulfill({ json: { projects: [], attempt_of: {} } }));
  await page.reload();
  const list = page.locator(".reviews");
  await expect(list.getByText("No previous projects.")).toBeVisible();

  expect((await box(page.getByRole("banner").first())).height).toBeLessThan(64);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Welcome back, researcher.with.a.long.name");
  await expectNoSideways(page);

  // the form starts under the whole list, its last line included, and stays there on scrolling
  const last = list.getByRole("listitem").last();
  const form = page.locator("form.sheet");
  for (const scroll of [0, 300]) {
    await page.locator("main.home").evaluate((el, top) => (el.scrollTop = top), scroll);
    const end = await box(last);
    expect((await box(form)).y).toBeGreaterThanOrEqual(end.y + end.height);
  }

  // everything of the account is in the menu, inside the window
  const menu = page.getByRole("button", { name: "Menu" });
  await expect(page.getByRole("button", { name: "Log out" })).toBeHidden();
  await menu.click();
  for (const item of [
    page.getByText("Logged in as researcher.with.a.long.name@example.org"),
    page.getByRole("link", { name: "Where your papers go" }),
    page.getByRole("button", { name: "Feedback" }),
    page.getByRole("button", { name: "Model connections" }),
    page.getByRole("link", { name: "Admin" }),
    page.getByRole("button", { name: "Log out" }),
  ]) {
    await expect(item).toBeInViewport({ ratio: 1 });
  }
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(page.getByRole("button", { name: "Log out" })).toBeHidden();
});

test("a review on a phone keeps most of the window for the work and never scrolls sideways", async ({ page }) => {
  await startReview(page, "Scoping", "Phone");
  await approveProtocol(page);
  await page.setViewportSize(PHONE);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Gather papers", level: 1 })).toBeVisible();
  const stages = page.getByRole("navigation", { name: "Review stages" });
  // every stage is in the window, not only the first ones
  for (const name of ["Project", "Scoping", "Gather", "Filter", "Review", "Synthesis"]) {
    await expect(stages.getByRole("button", { name })).toBeInViewport({ ratio: 1 });
  }
  expect((await box(page.locator(".stage-scroll"))).height).toBeGreaterThan(PHONE.height * 0.65);
  await expectNoSideways(page);
  for (const name of ["Project", "Scoping"]) {
    await stages.getByRole("button", { name }).click();
    await expect(stages.getByRole("button", { name })).toHaveAttribute("aria-pressed", "true");
    await expectNoSideways(page);
  }
});
