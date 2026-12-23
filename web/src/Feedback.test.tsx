import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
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
  window.location.hash = "";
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
    window.location.hash = "demo";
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
});
