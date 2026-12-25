import { act, fireEvent, render, screen } from "@testing-library/react";
import React from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import Dialog from "./Dialog";

function show(props: Partial<Parameters<typeof Dialog>[0]> = {}) {
  const onClose = vi.fn();
  render(
    <>
      <button type="button">Behind</button>
      <Dialog title="Settings" onClose={onClose} {...props}>
        <button type="button">First</button>
        <input aria-label="Name" />
        <button type="button">Last</button>
      </Dialog>
    </>,
  );
  return onClose;
}

describe("Dialog (H14-2c1)", () => {
  it("is a modal dialog named by its heading, with the cursor on the heading", () => {
    show();
    const dialog = screen.getByRole("dialog", { name: "Settings" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAttribute("data-keys", "own"); // the page's own shortcuts stay off
    expect(screen.getByRole("heading", { name: "Settings" })).toHaveFocus();
    expect(dialog).not.toHaveClass("wide");
  });

  it("is wide when asked, and leaves the cursor to a caller that places it", () => {
    show({ wide: true, ownFocus: true });
    expect(screen.getByRole("dialog", { name: "Settings" })).toHaveClass("modal", "wide");
    expect(screen.getByRole("heading", { name: "Settings" })).not.toHaveFocus();
  });

  it("keeps Tab inside: from the last control to the first, and Shift+Tab back to the last (#593)", async () => {
    show();
    await userEvent.tab(); // from the heading
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
    await userEvent.tab();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Behind" })).not.toHaveFocus();
  });

  it("goes to the last control on Shift+Tab from the heading, never to the page behind", async () => {
    show();
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
  });

  it("stays on the heading when it has nothing to move to", async () => {
    const onClose = vi.fn();
    render(
      <>
        <button type="button">Behind</button>
        <Dialog title="Notice" onClose={onClose}>
          <p>Nothing to press.</p>
        </Dialog>
      </>,
    );
    await userEvent.tab();
    expect(screen.getByRole("heading", { name: "Notice" })).toHaveFocus();
  });

  it("counts a radio group as one stop: Shift+Tab from a later radio goes to the last control", async () => {
    render(
      <>
        <button type="button">Behind</button>
        <Dialog title="Kind" onClose={() => {}}>
          {["Problem", "Idea", "Other"].map((kind, i) => (
            <label key={kind}>
              <input type="radio" name="kind" defaultChecked={i === 0} /> {kind}
            </label>
          ))}
          <input aria-label="Text" />
          <button type="button">Send</button>
        </Dialog>
      </>,
    );
    await userEvent.click(screen.getByRole("radio", { name: "Idea" })); // the group's stop is now this one
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Send" })).toHaveFocus();
    await userEvent.tab(); // from the last control: to the group's checked radio, not its first
    expect(screen.getByRole("radio", { name: "Idea" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Behind" })).not.toHaveFocus();
  });

  it("goes round from a radio group that comes last", async () => {
    render(
      <Dialog title="Kind" onClose={() => {}}>
        <button type="button">First</button>
        <label>
          <input type="radio" name="kind" defaultChecked /> Problem
        </label>
        <label>
          <input type="radio" name="kind" /> Idea
        </label>
      </Dialog>,
    );
    await userEvent.click(screen.getByRole("radio", { name: "Idea" }));
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
  });

  it("brings focus back in when the control that had it is removed, for Tab and for Shift+Tab", async () => {
    function Vanishing() {
      const [shown, setShown] = React.useState(true);
      return (
        <Dialog title="Steps" onClose={() => {}}>
          <button type="button">First</button>
          {shown && (
            <button type="button" onClick={() => setShown(false)}>
              Go
            </button>
          )}
          <button type="button">Last</button>
        </Dialog>
      );
    }
    render(
      <>
        <button type="button">Behind</button>
        <Vanishing />
      </>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Go" })); // the pressed button is gone
    expect(document.body).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
    act(() => (document.activeElement as HTMLElement).blur());
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
  });

  it("goes to the last control on Shift+Tab after a click on the dialog's plain text", async () => {
    render(
      <>
        <button type="button">Behind</button>
        <Dialog title="Read" onClose={() => {}}>
          <p>Some words to read.</p>
          <button type="button">First</button>
          <button type="button">Last</button>
        </Dialog>
      </>,
    );
    await userEvent.click(screen.getByText("Some words to read."));
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Last" })).toHaveFocus();
  });

  it("gives focus back to the button that opened it when it closes", async () => {
    function Opener() {
      const [open, setOpen] = React.useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open
          </button>
          {open && (
            <Dialog title="Settings" onClose={() => setOpen(false)}>
              <button type="button">Inside</button>
            </Dialog>
          )}
        </>
      );
    }
    render(<Opener />);
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(screen.getByRole("heading", { name: "Settings" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open" })).toHaveFocus();
  });

  it("puts the cursor on the heading when the caller's own field cannot take it", async () => {
    function Caller() {
      const field = React.useRef<HTMLInputElement>(null);
      React.useEffect(() => {
        field.current?.focus(); // disabled: refused
      }, []);
      return (
        <Dialog title="Budget" ownFocus onClose={() => {}}>
          <input ref={field} aria-label="Amount" disabled />
        </Dialog>
      );
    }
    render(
      <>
        <button type="button">Behind</button>
        <Caller />
      </>,
    );
    await screen.findByRole("dialog", { name: "Budget" });
    await vi.waitFor(() => expect(screen.getByRole("heading", { name: "Budget" })).toHaveFocus());
  });

  it("closes on Escape and on a click on the backdrop, not on a click inside", async () => {
    const onClose = show();
    await userEvent.click(screen.getByRole("button", { name: "First" }));
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("dialog").parentElement!);
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("does not close when a selection starts inside and ends on the backdrop", () => {
    const onClose = show();
    const backdrop = screen.getByRole("dialog").parentElement!;
    fireEvent.mouseDown(screen.getByLabelText("Name"));
    fireEvent.click(backdrop);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("does not close while busy, by Escape or by the backdrop", async () => {
    const onClose = show({ busy: true });
    await userEvent.keyboard("{Escape}");
    await userEvent.click(screen.getByRole("dialog").parentElement!);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("is a form when given a submit handler", async () => {
    const onSubmit = vi.fn((event: React.FormEvent) => event.preventDefault());
    render(
      <Dialog title="Send" onClose={() => {}} onSubmit={onSubmit}>
        <button type="submit">Send it</button>
      </Dialog>,
    );
    expect(screen.getByRole("dialog", { name: "Send" }).tagName).toBe("FORM");
    await userEvent.click(screen.getByRole("button", { name: "Send it" }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});
