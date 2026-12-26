import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import Dialog from "./Dialog";
import { keepTabInside, onTop, tabStops, useFocusBack, useTabInside } from "./focus";

/** A side panel with markup of its own, as the paper viewer has. */
function Panel({ name, onClose }: { name: string; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  useFocusBack();
  useTabInside(box);
  useEffect(() => {
    // as the paper viewer does: Escape closes it only while it is the one on top
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && onTop(box.current)) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div ref={box} role="dialog" aria-modal="true" aria-label={name}>
      <button type="button" autoFocus>
        {name} first
      </button>
      <button type="button" onClick={onClose}>
        Close {name}
      </button>
    </div>
  );
}

function Page() {
  const [dialog, setDialog] = useState(false);
  const [panel, setPanel] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setDialog(true)}>
        Open the dialog
      </button>
      {dialog && (
        <Dialog title="Outer" onClose={() => setDialog(false)}>
          <button type="button" onClick={() => setPanel(true)}>
            Open the panel
          </button>
          <button type="button">Outer last</button>
          {panel && <Panel name="Inner" onClose={() => setPanel(false)} />}
        </Dialog>
      )}
    </>
  );
}

describe("keeping focus inside what is open (#762)", () => {
  it("leaves a Tab alone that a control inside has already handled (#813)", () => {
    const box = document.createElement("div");
    box.innerHTML = '<button type="button">First</button><button type="button">Last</button>';
    document.body.append(box);
    const [first, last] = [...box.querySelectorAll("button")];
    last.focus();
    const handled = new KeyboardEvent("keydown", { key: "Tab", cancelable: true });
    handled.preventDefault();
    keepTabInside(handled, box);
    expect(last).toHaveFocus(); // not sent round to the first
    const plain = new KeyboardEvent("keydown", { key: "Tab", cancelable: true });
    keepTabInside(plain, box);
    expect(first).toHaveFocus();
    box.remove();
  });

  it("closes only the panel on top on Escape, then the dialog under it on the next", async () => {
    render(<Page />);
    await userEvent.click(screen.getByRole("button", { name: "Open the dialog" }));
    await userEvent.click(screen.getByRole("button", { name: "Open the panel" }));
    // the dialog's own Escape handler sees the key too: it leaves it to what is open over it
    expect(screen.getByRole("dialog", { name: "Inner" })).toBeInTheDocument();
    expect(onTop(screen.getByRole("dialog", { name: "Outer" }))).toBe(false);
    expect(onTop(screen.getByRole("dialog", { name: "Inner" }))).toBe(true);
    // both listen for Escape on the window: one press closes the panel alone
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Inner" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Outer" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Outer" })).not.toBeInTheDocument();
  });

  it("takes the inner one as on top when a dialog and a panel inside it are drawn in the same render", async () => {
    function Both() {
      return (
        <Dialog title="Outer" onClose={() => {}}>
          <button type="button">Outer first</button>
          <Panel name="Inner" onClose={() => {}} />
        </Dialog>
      );
    }
    render(<Both />);
    // the child's effect runs before the parent's, so the dialog registered last: it is still under
    expect(onTop(screen.getByRole("dialog", { name: "Inner" }))).toBe(true);
    expect(onTop(screen.getByRole("dialog", { name: "Outer" }))).toBe(false);
    const inner = screen.getByRole("dialog", { name: "Inner" });
    for (let press = 0; press < 5; press += 1) {
      await userEvent.tab();
      expect(inner).toContainElement(document.activeElement as HTMLElement);
    }
  });

  it("keeps Tab inside a panel with its own markup, and gives focus back when it closes", async () => {
    function Lone() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open
          </button>
          {open && <Panel name="Viewer" onClose={() => setOpen(false)} />}
        </>
      );
    }
    render(<Lone />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    const panel = screen.getByRole("dialog", { name: "Viewer" });
    for (let press = 0; press < 5; press += 1) {
      await userEvent.tab();
      expect(panel).toContainElement(document.activeElement as HTMLElement);
    }
    await userEvent.click(screen.getByRole("button", { name: "Close Viewer" }));
    expect(screen.getByRole("button", { name: "Open" })).toHaveFocus();
  });

  it("lets only the innermost keep Tab when a panel is opened from a dialog, then hands it back", async () => {
    render(<Page />);
    await userEvent.click(screen.getByRole("button", { name: "Open the dialog" }));
    await userEvent.click(screen.getByRole("button", { name: "Open the panel" }));
    const inner = screen.getByRole("dialog", { name: "Inner" });
    // Tab goes round the panel, not out to the dialog's own buttons around it
    for (const shift of [false, true]) {
      for (let press = 0; press < 5; press += 1) {
        await userEvent.tab({ shift });
        expect(inner).toContainElement(document.activeElement as HTMLElement);
      }
    }
    await userEvent.click(screen.getByRole("button", { name: "Close Inner" }));
    // back on the button that opened the panel, and the dialog keeps Tab again
    expect(screen.getByRole("button", { name: "Open the panel" })).toHaveFocus();
    const outer = screen.getByRole("dialog", { name: "Outer" });
    for (let press = 0; press < 5; press += 1) {
      await userEvent.tab();
      expect(outer).toContainElement(document.activeElement as HTMLElement);
    }
  });

  it("counts a closed details' summary as a stop and not what it hides (#762)", () => {
    render(
      <div data-testid="box">
        <button type="button">Before</button>
        <details>
          <summary>Your note</summary>
          <textarea aria-label="Note" />
        </details>
        <button type="button">After</button>
      </div>,
    );
    const box = screen.getByTestId("box");
    const names = () => tabStops(box).map((el) => el.getAttribute("aria-label") ?? el.textContent);
    expect(names()).toEqual(["Before", "Your note", "After"]); // the hidden note is no stop
    box.querySelector("details")!.open = true;
    expect(names()).toEqual(["Before", "Your note", "Note", "After"]);
  });
});
