import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import Dialog from "./Dialog";
import { useFocusBack, useTabInside } from "./focus";

/** A side panel with markup of its own, as the paper viewer has. */
function Panel({ name, onClose }: { name: string; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  useFocusBack();
  useTabInside(box);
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
});
