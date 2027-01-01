// A phone (#981): 390 by 844, an iPhone's window. The owner's first look at the live site on one
// showed a header over a quarter of the screen and the New review form over the end of the list.
import { expect, test, type Locator } from "@playwright/test";
import { approveProtocol, expectNoSideways, logIn, PHONE, startReview } from "./steps";

async function box(part: Locator) {
  const found = await part.boundingBox();
  expect(found).not.toBeNull();
  return found!;
}

// a request still being answered by a test's own route when the test ends is no failure
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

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
  await expect(page.getByRole("button", { name: "Feedback" })).toBeInViewport({ ratio: 1 }); // not behind it
  await menu.click();
  for (const item of [
    page.getByText("Logged in as researcher.with.a.long.name@example.org"),
    page.getByRole("link", { name: "Where your papers go" }),
    page.getByRole("button", { name: "Model connections" }),
    page.getByRole("button", { name: "Change password" }),
    page.getByRole("link", { name: "Admin" }),
    page.getByRole("button", { name: "Log out" }),
  ]) {
    await expect(item).toBeInViewport({ ratio: 1 });
  }
  // a dialog opened from the menu fits too (#994); nothing is sent when the new entries differ
  await page.getByRole("button", { name: "Change password" }).click();
  const dialog = page.getByRole("dialog", { name: "Change password" });
  await dialog.getByLabel("Current password").fill("the old pass phrase");
  await dialog.getByLabel("New password", { exact: true }).fill("a new pass phrase");
  await dialog.getByLabel("New password again").fill("a new pass phrose");
  await dialog.getByRole("button", { name: "Change password" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("The two new passwords are not the same.");
  await expect(dialog.getByRole("button", { name: "Change password" })).toBeInViewport({ ratio: 1 });
  await expectNoSideways(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(page.getByRole("button", { name: "Log out" })).toBeHidden();

  // in a wide window the long name stands beside Menu, cut short, and is whole in the menu (#1038)
  await page.setViewportSize({ width: 1280, height: 800 });
  const beside = page.locator(".account-name");
  await expect(beside).toBeVisible();
  expect(await beside.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
  await expect(menu).toBeInViewport({ ratio: 1 });
  await menu.click();
  await expect(page.getByText("Logged in as researcher.with.a.long.name@example.org")).toBeInViewport({ ratio: 1 });
});

test("a review on a phone keeps most of the window for the work and never scrolls sideways", async ({ page }) => {
  await startReview(page, "Scoping", "Phone");
  await approveProtocol(page);
  await page.setViewportSize(PHONE);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Gather papers", level: 1 })).toBeVisible();
  // the header is one line that leaves the review's name room beside its buttons (#1038)
  const name = page.getByRole("navigation", { name: "Where you are" }).locator("[aria-current=page]");
  for (const width of [320, 360, PHONE.width]) {
    await page.setViewportSize({ ...PHONE, width });
    const feedback = (await box(page.getByRole("button", { name: "Feedback" }))).x;
    const [title, attempts] = [await box(name), await box(page.getByRole("button", { name: "Attempts" }))];
    expect(title.width, `the name at ${width}px`).toBeGreaterThan(100);
    expect(title.x + title.width).toBeLessThanOrEqual(feedback);
    expect(attempts.height, `Attempts at ${width}px`).toBeGreaterThanOrEqual(24); // for a finger (#1040)
    expect(attempts.x + attempts.width, `Attempts at ${width}px`).toBeLessThanOrEqual(feedback);
    expect((await box(page.locator(".app > header"))).height).toBeLessThan(72);
    for (const control of ["Attempts", "Feedback", "Menu"]) await expect(page.getByRole("button", { name: control })).toBeInViewport({ ratio: 1 });
    await expectNoSideways(page);
  }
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

  // the people of the review, one with a username no column has room for
  await page.route(/\/api\/projects\/[^/]+\/members$/, (route) =>
    route.fulfill({ json: { members: [{ username: "dana", role: "owner" }, { username: "researcher.with.a.long.name@example.org", role: "reviewer" }] } }),
  );
  await page.getByRole("button", { name: "Members" }).click();
  await expect(page.getByRole("cell", { name: "researcher.with.a.long.name@example.org" })).toBeVisible();
  await expectNoSideways(page);
});
