import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { createPortal } from "react-dom";
import { describe, expect, it } from "vitest";
import AccountMenu from "./AccountMenu";
import Dialog from "./Dialog";

// jsdom loads no styles: the items are always "visible" here, so the tests read aria-expanded.
// What is shown when is e2e/phone.e2e.ts and e2e/narrow.e2e.ts.

function WithDialog() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Feedback
      </button>
      {open && createPortal(<Dialog title="Feedback" onClose={() => setOpen(false)}>Text</Dialog>, document.body)}
    </>
  );
}

function page() {
  render(
    <>
      <AccountMenu username="dana">
        <WithDialog />
      </AccountMenu>
      <p>The page</p>
      <a href="#next">Next on the page</a>
    </>,
  );
  return screen.getByRole("button", { name: "Menu" });
}

describe("AccountMenu", () => {
  it("keeps the control given beside the button out of the menu, and closes the menu on its press", async () => {
    render(
      <AccountMenu username="dana" beside={<button type="button">Feedback</button>}>
        <button type="button">Log out</button>
      </AccountMenu>,
    );
    const menu = screen.getByRole("button", { name: "Menu" });
    await userEvent.click(menu);
    expect(document.getElementById("account-items")).not.toContainElement(screen.getByRole("button", { name: "Feedback" }));
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("opens and closes on its button, on a press outside and on Escape, which gives focus back", async () => {
    const menu = page();
    expect(menu).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(menu);
    await userEvent.click(screen.getByText("The page"));
    expect(menu).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(menu);
    await userEvent.tab();
    await userEvent.keyboard("{Escape}");
    expect(menu).toHaveAttribute("aria-expanded", "false");
    expect(menu).toHaveFocus();
  });

  it("closes when Tab goes past its last control into the page", async () => {
    const menu = page();
    await userEvent.click(menu);
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Feedback" })).toHaveFocus();
    expect(menu).toHaveAttribute("aria-expanded", "true");
    await userEvent.tab();
    expect(screen.getByRole("link", { name: "Next on the page" })).toHaveFocus();
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("stays open under a dialog opened from it, whose Escape closes the dialog alone", async () => {
    const menu = page();
    await userEvent.click(menu);
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    await userEvent.click(screen.getByText("Text"));
    expect(menu).toHaveAttribute("aria-expanded", "true");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(menu).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Feedback" })).toHaveFocus();
  });
});
