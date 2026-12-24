// Check a model from the Filter page (H13-6c, #624): a person decides ten papers of a database
// export (fixtures/ten.ris) at title/abstract, sees the estimate for a check of ten, starts it and
// reads its result. On the fake runtime the model includes every paper (script.json's last filter
// rule), so it disagrees on each of the five the person excluded.
import { expect, test } from "@playwright/test";
import { approveProtocol, expectPlace, FIXTURES, stage, startReview } from "./steps";

const INCLUDED = [
  "Long-context question answering with LLMs",
  "Evaluating LLMs on legal contracts",
  "LLM summaries of clinical notes",
  "Retrieval-augmented LLMs for long reports",
  "A benchmark of LLMs on scientific papers",
];
const EXCLUDED = [
  "Soil moisture sensing in vineyards",
  "Bridge fatigue under cyclic loads",
  "Coral reef bleaching surveys",
  "Traffic signal timing at rural junctions",
  "Glacier retreat from satellite images",
];

test("a model check from the Filter page, on papers the person decided", async ({ page }) => {
  await startReview(page, "Scoping", "Model check");
  await approveProtocol(page);

  const form = page.getByRole("form", { name: "Import a database export" });
  await form.getByRole("button", { name: "Export file" }).setInputFiles(FIXTURES + "ten.ris");
  await form.getByRole("textbox", { name: "Source" }).fill("Example index");
  await form.getByRole("textbox", { name: "Date of the search" }).fill("2026-12-01");
  await form.getByRole("textbox", { name: "Query, exactly as run" }).fill('"language model"');
  await form.getByRole("button", { name: "Import" }).click();
  await expectPlace(page, "Gather papers", "gather.upload · awaiting review", "protocol v1", "10 papers");
  await page.getByRole("button", { name: "Next: screen the papers" }).click();
  await expect(stage(page, "Gather")).toContainText("Done");

  await stage(page, "Filter").click();
  await expectPlace(page, "Filter papers", "filter · not started", "protocol v1", "10 papers");
  const queue = page.getByRole("region", { name: "Papers" });
  let labelled = 0;
  for (const [titles, decision, reason] of [
    [INCLUDED, "Include", "Evaluates an LLM."],
    [EXCLUDED, "Exclude", "Not about LLMs."],
  ] as const) {
    for (const title of titles) {
      await queue.getByRole("button", { name: new RegExp(`^${title}`) }).click();
      await expect(page.getByRole("heading", { name: title, level: 2 })).toBeVisible();
      const mine = page.getByRole("region", { name: "Your decision" });
      await mine.getByRole("radio", { name: decision }).click();
      await expect(mine.getByRole("radio", { name: decision })).toBeChecked();
      await mine.getByRole("textbox", { name: "Reason" }).fill(reason);
      await mine.getByRole("button", { name: "Save decision" }).click();
      labelled += 1; // the page moves on to the next paper once the save is read back
      await expect(page.getByRole("region", { name: "Screening progress" })).toContainText(
        labelled < 10 ? `${labelled} of 10 labelled by you` : "Not needed: people screened every paper",
      );
    }
  }

  const panel = page.getByRole("region", { name: "Check a model" });
  await panel.getByRole("spinbutton", { name: "Papers" }).fill("10");
  await expect(panel.getByRole("region", { name: "Cost estimate of the model check" })).toContainText("10 papers");
  await panel.getByRole("button", { name: "Check the model" }).click();
  const result = panel.getByRole("article", { name: /^Check of Fake \(tests\)/ });
  await expect(result).toContainText("Agreement50% of 10 papers", { timeout: 30_000 });
  await expect(result).toContainText("Cohen's κ0.00");
  await expect(result.getByRole("table")).toContainText("5 disagreements");
  await expect(result.getByRole("row", { name: /^Coral reef bleaching surveys exclude include/ })).toBeVisible();
});
