// Attempts (H13-4b, #632): a person makes an attempt of a new review, approves a protocol in it, goes
// back to the original from the family list and finds it where it was: scoping not started, no
// protocol, an empty chat.
import { expect, test } from "@playwright/test";
import { approveProtocol, expectPlace, startReview } from "./steps";

test("an attempt is made and changed, and the original is unchanged when reopened", async ({ page }) => {
  const title = await startReview(page, "Scoping", "Attempts");
  // the address after Start scoping is /reviews/<slug>/scoping; the review's own is /reviews/<slug>
  const original = new URL(page.url()).pathname.split("/").slice(0, 3).join("/");

  await page.getByRole("button", { name: "Attempts" }).click();
  const dialog = page.getByRole("dialog", { name: "Attempts" });
  await expect(dialog.getByRole("button", { name: title, exact: true })).toHaveAttribute("aria-current", "true");
  await dialog.getByRole("button", { name: "Start an attempt" }).click();
  await dialog.getByRole("textbox", { name: "Attempt name" }).fill("Other questions");
  await dialog.getByRole("textbox", { name: "Note" }).fill("Ask about long documents only");
  await dialog.getByRole("button", { name: "Start", exact: true }).click();

  await expect(page).toHaveURL(/\/reviews\/[^/]+-attempt-1$/);
  const crumbs = page.getByRole("navigation", { name: "Where you are" });
  await expect(crumbs.getByText("Other questions", { exact: true })).toBeVisible();
  await expect(crumbs.getByText(new RegExp(`^attempt of ${title}, from event \\d+$`))).toBeVisible();
  await expectPlace(page, "Scoping", "scoping · not started", "protocol v0");
  await approveProtocol(page); // the change: the attempt's protocol is approved

  await page.getByRole("button", { name: "Attempts" }).click();
  await expect(dialog.getByRole("button", { name: "Other questions" })).toContainText("Gather, not started");
  await dialog.getByRole("button", { name: title, exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`${original}$`));
  await expectPlace(page, "Scoping", "scoping · not started", "protocol v0", "0 papers");
  const chat = page.getByRole("complementary", { name: "Project chat" });
  await expect(chat.getByText("Tell the agent about your review.")).toBeVisible();
  await expect(chat.getByText("How are LLMs evaluated on long documents?")).toHaveCount(0);
});
