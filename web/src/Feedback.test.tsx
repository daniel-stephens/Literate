import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { typing } from "./Workbench";
import type { Session } from "./SignIn";

const SESSION: Session = {
  account: { username: "dana", admin: false },
  logOut: () => {},
};

/** A server with one project, answering POST /feedback with `answer`; returns the bodies sent to it. */
function serve(answer: [number, unknown]) {
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const reply = (code: number, body: unknown) =>
        new Response(JSON.stringify(body), { status: code });
      if (url === "/api/feedback" && init?.method === "POST") {
        sent.push(JSON.parse(String(init.body)));
        return reply(...answer);
      }
      if (url === "/api/projects") return reply(200, { projects: [] });
      return reply(404, { detail: "not in this test" });
    }),
  );
  return sent;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("The Feedback button", () => {
  it("is in the header for a logged-in person, and not without a session", () => {
    serve([201, { id: 1 }]);
    const { unmount } = render(<App session={SESSION} />);
    expect(
      within(screen.getAllByRole("banner")[0]).getByRole("button", {
        name: "Feedback",
      }),
    ).toBeInTheDocument();
    unmount();
    render(<App />);
    expect(
      screen.queryByRole("button", { name: "Feedback" }),
    ).not.toBeInTheDocument();
  });

  it("sends the kind, the text, the path and the open project, and says thanks", async () => {
    const sent = serve([201, { id: 7 }]);
    window.history.replaceState(null, "", "/reviews/demo");
    render(<App session={SESSION} />);
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    const dialog = screen.getByRole("dialog", { name: "Feedback" });
    const box = within(dialog).getByRole("textbox", { name: "Your comment" });
    expect(box).toHaveFocus();
    expect(within(dialog).getByRole("button", { name: "Send" })).toBeDisabled();
    await userEvent.click(
      within(dialog).getByRole("radio", { name: "An idea" }),
    );
    await userEvent.type(box, "Add a dark mode");
    expect(dialog).toHaveTextContent("15 of 5000 characters");
    await userEvent.click(within(dialog).getByRole("button", { name: "Send" }));
    expect(await within(dialog).findByRole("status")).toHaveTextContent(
      "Thanks, sent",
    );
    expect(sent).toEqual([
      {
        kind: "idea",
        text: "Add a dark mode",
        page: window.location.pathname,
        project: "demo",
      },
    ]);
  });

  it("shows the server's error", async () => {
    serve([
      429,
      {
        detail:
          "You have sent a lot of feedback in the last hour: try again in 5 minutes",
      },
    ]);
    render(<App session={SESSION} />);
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your comment" }),
      "It broke",
    );
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "try again in 5 minutes",
    );
    expect(screen.queryByText("Thanks, sent")).not.toBeInTheDocument();
  });

  it("keeps Tab inside the dialog, from a chosen kind backwards and after a send (H14-2c1, #593)", async () => {
    serve([201, { id: 7 }]);
    render(<App session={SESSION} />);
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    const dialog = screen.getByRole("dialog", { name: "Feedback" });
    // the kinds are one stop: Shift+Tab from a later one goes to the dialog's last control
    await userEvent.click(within(dialog).getByRole("radio", { name: "An idea" }));
    await userEvent.tab({ shift: true });
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    expect(document.activeElement).not.toBe(within(dialog).getByRole("radio", { name: "An idea" }));
    // after a send the Send button is disabled: Tab still lands inside the dialog
    await userEvent.type(within(dialog).getByRole("textbox", { name: "Your comment" }), "Thanks");
    await userEvent.click(within(dialog).getByRole("button", { name: "Send" }));
    expect(await within(dialog).findByText("Thanks, sent")).toBeInTheDocument();
    await userEvent.tab();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    await userEvent.tab();
    await userEvent.tab();
    await userEvent.tab();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
  });

  it("closes on Escape and on Cancel, and gives focus back to the button", async () => {
    serve([201, { id: 1 }]);
    render(<App session={SESSION} />);
    const button = screen.getByRole("button", { name: "Feedback" });
    await userEvent.click(button);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(button).toHaveFocus();
    await userEvent.click(button);
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(button).toHaveFocus();
  });

  it("keeps page shortcuts (a, i, e, u) from acting behind the open dialog", async () => {
    serve([201, { id: 1 }]);
    render(<App session={SESSION} />);
    const press = () => new KeyboardEvent("keydown", { key: "a" });
    expect(typing(press())).toBe(false); // no dialog: the screening shortcut may act
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    screen.getByRole("button", { name: "Cancel" }).focus();
    expect(typing(press())).toBe(true); // the dialog has the keyboard
  });

  it("keeps the comment read-only while it is being sent", async () => {
    let finish: (r: Response) => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url === "/api/feedback"
          ? new Promise<Response>((resolve) => (finish = resolve))
          : Promise.resolve(new Response(JSON.stringify({ projects: [] }), { status: 200 })),
      ),
    );
    render(<App session={SESSION} />);
    await userEvent.click(screen.getByRole("button", { name: "Feedback" }));
    await userEvent.type(screen.getByRole("textbox", { name: "Your comment" }), "slow");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(screen.getByRole("textbox", { name: "Your comment" })).toHaveAttribute("readonly");
    finish(new Response(JSON.stringify({ id: 2 }), { status: 201 }));
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Your comment" })).not.toHaveAttribute("readonly"),
    );
  });
});
