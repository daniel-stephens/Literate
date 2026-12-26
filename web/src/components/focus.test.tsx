import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import Dialog from "./Dialog";
import { NEEDS_CHECK, keepTabInside, onTop, tabStops, useFocusBack, useFocusBackAcross, useTabInside } from "./focus";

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

/** A filtered table: its rows, a chip row, and a panel of the chain naming the cell it shows. */
function Table({ chip }: { chip: boolean }) {
  const [rows, setRows] = useState(["A", "B, revisited", "B"]);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <section aria-label="Answers">
        <button type="button" aria-pressed="true">
          Summary table
        </button>
        {chip && (
          <div className="chips">
            <button type="button" aria-pressed="true">
              Needs you
            </button>
          </div>
        )}
        {rows.map((row) => (
          <button key={row} type="button" aria-label={`Q1 for ${row}${NEEDS_CHECK}`} onClick={() => setOpen(row)}>
            {row}
          </button>
        ))}
      </section>
      {open !== null && <ChainPanel shows={open} onClose={() => setOpen(null)} onLeave={(row) => setRows((all) => all.filter((r) => r !== row))} onShow={setOpen} />}
    </>
  );
}

function ChainPanel({ shows, onClose, onLeave, onShow }: { shows: string; onClose: () => void; onLeave: (row: string) => void; onShow: (row: string) => void }) {
  useFocusBackAcross("table", `Q1 for ${shows}`);
  return (
    <div role="dialog" data-focus-chain="table">
      <button type="button" onClick={() => onLeave("A")}>
        A leaves
      </button>
      <button type="button" onClick={() => onLeave(shows)}>
        This leaves
      </button>
      <button type="button" onClick={() => onShow("B")}>
        Show B
      </button>
      <button type="button" onClick={onClose}>
        Close
      </button>
    </div>
  );
}

describe("focus when the opener has left the table (#878)", () => {
  it("goes to the cell of what the panel showed last, not one whose title continues with a comma", async () => {
    render(<Table chip />);
    await userEvent.click(screen.getByRole("button", { name: /^Q1 for A,/ }));
    await userEvent.click(screen.getByRole("button", { name: "Show B" })); // the panel now shows B
    await userEvent.click(screen.getByRole("button", { name: "A leaves" })); // the opener's row left
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: `Q1 for B${NEEDS_CHECK}` })).toHaveFocus();
  });

  it("goes to the chosen chip when that cell has left too, else to the table's section", async () => {
    for (const chip of [true, false]) {
      const { unmount } = render(<Table chip={chip} />);
      await userEvent.click(screen.getByRole("button", { name: /^Q1 for A,/ }));
      await userEvent.click(screen.getByRole("button", { name: "This leaves" }));
      await userEvent.click(screen.getByRole("button", { name: "Close" }));
      if (chip) expect(screen.getByRole("button", { name: "Needs you" })).toHaveFocus();
      else expect(screen.getByRole("button", { name: "Summary table" })).not.toHaveFocus(); // a view toggle is no chip
      if (!chip) expect(screen.getByRole("region", { name: "Answers" })).toHaveFocus();
      expect(document.body).not.toHaveFocus();
      unmount();
    }
  });

  it("still goes back to the opener while it is on the page", async () => {
    render(<Table chip />);
    await userEvent.click(screen.getByRole("button", { name: /^Q1 for A,/ }));
    await userEvent.click(screen.getByRole("button", { name: "Show B" }));
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: /^Q1 for A,/ })).toHaveFocus();
  });
});
