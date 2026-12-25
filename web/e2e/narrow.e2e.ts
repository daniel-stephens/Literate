// The frame in a narrow window (H14-1c1, #667): under 880px the stages are a row above the work
// area and the header wraps instead of running over, so every control stays inside the window.
import { expect, test, type Locator } from "@playwright/test";
import { startReview } from "./steps";

const WIDTH = 860;

async function box(part: Locator) {
  const found = await part.boundingBox();
  expect(found).not.toBeNull();
  return found!;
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

  // the header's controls are inside the window and do not overlap the review's name
  const where = page.getByRole("navigation", { name: "Where you are" });
  await expect(where.getByRole("link", { name: "All reviews" })).toBeVisible();
  const name = await box(where);
  for (const control of [
    page.getByRole("button", { name: "Log out" }),
    page.getByRole("button", { name: "Feedback" }),
    page.getByRole("button", { name: "Model connections" }),
    page.getByRole("link", { name: "Where your papers go" }),
  ]) {
    const at = await box(control);
    expect(at.x).toBeGreaterThanOrEqual(0);
    expect(at.x + at.width).toBeLessThanOrEqual(WIDTH);
    const apart = at.x >= name.x + name.width || at.x + at.width <= name.x || at.y >= name.y + name.height || at.y + at.height <= name.y;
    expect(apart).toBe(true);
  }
  // and still work
  await page.getByRole("navigation", { name: "Review stages" }).getByRole("button", { name: "Project" }).click();
  await expect(page.getByRole("heading", { name: "Project settings", level: 1 })).toBeVisible();
});
