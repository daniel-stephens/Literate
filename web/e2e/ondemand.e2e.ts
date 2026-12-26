// A page whose code cannot be fetched (H14-3a, #807): its place says so, Try again fetches the file
// again (some browsers could keep a failed module fetch for the life of the page; Chromium does
// not), and focus goes to the page's place, not to the document.
import { expect, test } from "@playwright/test";
import { approveProtocol, startReview } from "./steps";

test("a page's code that could not be fetched is fetched again on Try again", async ({ page }) => {
  await startReview(page, "Scoping", "On demand");
  let asked = 0;
  let gone = true; // as after a deploy, or with the connection dropped
  await page.route(/\/GatherPage\.tsx|\/GatherPage-[\w-]+\.js/, async (route) => {
    asked += 1;
    return gone ? route.fulfill({ status: 503, body: "gone" }) : route.continue();
  });
  await approveProtocol(page); // goes on to Gather, whose page is loaded on demand
  await expect(page.getByText("This part of the page could not be loaded.")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Review stages" })).toBeVisible(); // the app is still there
  gone = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("region", { name: "Your library" })).toBeVisible();
  expect(asked).toBe(2);
  expect(await page.evaluate(() => document.activeElement?.className)).toBe("on-demand-place");
});

test("the protocol page still scrolls after its code is fetched on Try again", async ({ page }) => {
  await startReview(page, "Scoping", "On demand protocol");
  await approveProtocol(page);
  let gone = true;
  await page.route(/\/ProtocolPage\.tsx|\/ProtocolPage-[\w-]+\.js/, (route) => (gone ? route.fulfill({ status: 503, body: "gone" }) : route.continue()));
  await page.getByRole("link", { name: "protocol v1" }).click();
  await expect(page.getByText("This part of the page could not be loaded.")).toBeVisible();
  gone = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.locator(".protocol-page")).toBeVisible();
  // a short window, so the page's content is taller than its place: it scrolls, within the window
  // (short enough that the page's content cannot fit, in the dev server and in the image alike)
  await page.setViewportSize({ width: 1280, height: 260 });
  await expect
    .poll(() => page.locator(".protocol-page").evaluate((el) => el.scrollHeight > el.clientHeight && el.getBoundingClientRect().bottom <= 260))
    .toBe(true);
});
