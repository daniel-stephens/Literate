// The frame in a narrow window (H14-1c1, #667): under 880px the stages are a row above the work
// area. The header is one line at every width, with the account behind Menu (#981, #1038).
import { expect, test, type Locator, type Page } from "@playwright/test";
import { logIn, startReview } from "./steps";

const WIDTH = 860;

async function box(part: Locator) {
  const found = await part.boundingBox();
  expect(found).not.toBeNull();
  return found!;
}

/** The header is one line in a window `width` wide: Menu is beside the review's name and its Attempts
 * button, and the open menu has every control inside the window. */
async function expectHeaderFits(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 720 });
  const where = page.getByRole("navigation", { name: "Where you are" });
  await expect(where.getByRole("link", { name: "All reviews" })).toBeVisible();
  const name = await box(where);
  const attempts = await box(where.getByRole("button", { name: "Attempts" }));
  expect(attempts.x + attempts.width).toBeLessThanOrEqual(name.x + name.width + 1); // inside its own group
  const menu = page.getByRole("button", { name: "Menu" });
  const at = await box(menu);
  const feedback = await box(page.getByRole("button", { name: "Feedback" })); // in view with the menu closed
  expect(feedback.x).toBeGreaterThanOrEqual(name.x + name.width);
  expect(feedback.x + feedback.width).toBeLessThanOrEqual(at.x);
  expect(at.x, `Menu at ${width}px`).toBeGreaterThanOrEqual(name.x + name.width);
  expect(at.x + at.width).toBeLessThanOrEqual(width);
  expect((await box(page.locator(".app > header"))).height, `the header at ${width}px`).toBeLessThan(72);
  await expect(page.getByRole("button", { name: "Log out" })).toBeHidden();
  await menu.click();
  for (const control of [
    page.getByRole("button", { name: "Log out" }),
    page.getByRole("button", { name: "Model connections" }),
    page.getByRole("link", { name: "Where your papers go" }),
  ]) {
    await expect(control).toBeInViewport({ ratio: 1 });
    await control.click({ trial: true }); // nothing of the page lies over it
  }
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(page.getByRole("button", { name: "Log out" })).toBeHidden();
}

test("a narrow window keeps the stages above the work area and the header inside the window", async ({ page }) => {
  await startReview(page, "Scoping", "Narrow window with a long review name to fit");
  await page.setViewportSize({ width: WIDTH, height: 720 });

  // the stages are a row above the work area
  const stages = await box(page.getByRole("navigation", { name: "Review stages" }));
  const heading = await box(page.getByRole("heading", { name: "Scoping", level: 1 }));
  expect(stages.y + stages.height).toBeLessThanOrEqual(heading.y);
  const first = await box(page.getByRole("navigation", { name: "Review stages" }).getByRole("button", { name: "Project" }));
  const second = await box(page.getByRole("navigation", { name: "Review stages" }).getByRole("button", { name: "Scoping" }));
  expect(second.x).toBeGreaterThan(first.x); // side by side, not a column
  expect(Math.abs(second.y - first.y)).toBeLessThan(4);

  for (const width of [1536, 1280, 1000, 940, 881, WIDTH]) await expectHeaderFits(page, width);
  // the stages still work
  await page.getByRole("navigation", { name: "Review stages" }).getByRole("button", { name: "Project" }).click();
  await expect(page.getByRole("heading", { name: "Project settings", level: 1 })).toBeVisible();

  // no room for the agent panel's column (H14-1c2): loaded in a narrow window it starts hidden,
  // and the Chat button opens it over the page
  await page.reload();
  const chat = page.getByRole("complementary", { name: "Project chat" });
  await expect(page.getByRole("button", { name: /^Open chat/ })).toBeVisible();
  await expect(chat).toHaveCount(0);
  await page.getByRole("button", { name: /^Open chat/ }).click();
  await expect(chat.getByRole("textbox", { name: "Message" })).toBeFocused();
  const panel = await box(chat);
  expect(panel.x).toBeGreaterThanOrEqual(0);
  expect(panel.x + panel.width).toBeLessThanOrEqual(WIDTH);
  await chat.getByRole("button", { name: "Hide chat" }).click();
  await expect(chat).toHaveCount(0);
});

test("a short window can scroll to the log-in button, and a failed log-out leaves the whole app in the window (#537)", async ({ page }) => {
  await page.route((url) => url.hostname !== "localhost", (route) => route.abort());
  await page.setViewportSize({ width: 1000, height: 260 });
  await page.goto("/");
  const button = page.getByRole("form", { name: "Log in" }).getByRole("button", { name: "Log in" });
  await expect(button).toBeAttached();
  expect((await box(button)).y).toBeGreaterThan(260); // below the window to begin with
  await page.mouse.move(500, 130);
  await page.mouse.wheel(0, 2000);
  await expect.poll(async () => (await box(button)).y + (await box(button)).height).toBeLessThanOrEqual(260);

  // a log-out the server refuses says so above the app; the app takes what is left of the window
  await page.setViewportSize({ width: 1280, height: 720 });
  await logIn(page);
  await page.route("**/api/auth/logout", (route) => route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "the server could not end the session" }) }));
  await page.getByRole("button", { name: "Menu" }).click();
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "the server could not end the session" })).toBeVisible();
  const app = await box(page.locator(".session"));
  expect(app.y).toBeGreaterThan(0); // under the banner
  expect(app.y + app.height).toBeLessThanOrEqual(720);
});
