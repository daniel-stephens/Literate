// The frame in a narrow window (H14-1c1, #667): under 880px the stages are a row above the work
// area and the header wraps instead of running over, so every control stays inside the window.
import { expect, test, type Locator, type Page } from "@playwright/test";
import { startReview } from "./steps";

const WIDTH = 860;

async function box(part: Locator) {
  const found = await part.boundingBox();
  expect(found).not.toBeNull();
  return found!;
}

/** The header's controls are inside a window `width` wide and do not overlap the review's name
 * and its Attempts button. */
async function expectHeaderFits(page: Page, width: number): Promise<void> {
  await page.setViewportSize({ width, height: 720 });
  const where = page.getByRole("navigation", { name: "Where you are" });
  await expect(where.getByRole("link", { name: "All reviews" })).toBeVisible();
  const name = await box(where);
  const attempts = await box(where.getByRole("button", { name: "Attempts" }));
  expect(attempts.x + attempts.width).toBeLessThanOrEqual(name.x + name.width + 1); // inside its own group
  for (const control of [
    page.getByRole("button", { name: "Log out" }),
    page.getByRole("button", { name: "Feedback" }),
    page.getByRole("button", { name: "Model connections" }),
    page.getByRole("link", { name: "Where your papers go" }),
  ]) {
    const at = await box(control);
    expect(at.x).toBeGreaterThanOrEqual(0);
    expect(at.x + at.width).toBeLessThanOrEqual(width);
    for (const other of [name, attempts]) {
      const apart =
        at.x >= other.x + other.width || at.x + at.width <= other.x || at.y >= other.y + other.height || at.y + at.height <= other.y;
      expect(apart, `at ${width}px`).toBe(true);
    }
  }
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

  // the header wraps instead of running over, here and just above the point where it wraps
  for (const width of [WIDTH, 940, 1024, 1100]) await expectHeaderFits(page, width);
  await page.setViewportSize({ width: WIDTH, height: 720 });
  // and still work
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
