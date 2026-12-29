import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, onLoggedOut } from "./api";
import ChangePasswordButton from "./ChangePassword";

/** A server answering POST /auth/password with each of `answers` in turn; returns the bodies sent. */
function serve(...answers: [number, unknown][]) {
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      expect([url, init?.method]).toEqual(["/api/auth/password", "POST"]);
      sent.push(JSON.parse(String(init?.body)));
      const [status, body] = answers.shift()!;
      return new Response(JSON.stringify(body), { status });
    }),
  );
  return sent;
}

async function fill(current: string, next: string, again = next) {
  const dialog = screen.getByRole("dialog", { name: "Change password" });
  for (const [label, text] of [
    ["Current password", current],
    ["New password", next],
    ["New password again", again],
  ]) {
    const field = within(dialog).getByLabelText(label);
    await userEvent.clear(field);
    await userEvent.type(field, text);
  }
  await userEvent.click(within(dialog).getByRole("button", { name: "Change password" }));
}

const open = () => userEvent.click(screen.getByRole("button", { name: "Change password" }));

afterEach(() => vi.unstubAllGlobals());

describe("Change password", () => {
  it("starts in the current password's field, and no field shows what is typed", async () => {
    render(<ChangePasswordButton />);
    await open();
    expect(screen.getByLabelText("Current password")).toHaveFocus();
    for (const label of ["Current password", "New password", "New password again"]) {
      expect(screen.getByLabelText(label)).toHaveAttribute("type", "password");
    }
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change password" })).toHaveFocus();
  });

  it("sends nothing when the two new passwords differ", async () => {
    const sent = serve();
    render(<ChangePasswordButton />);
    await open();
    await fill("the old pass phrase", "a new pass phrase", "a new pass phrose");
    expect(screen.getByRole("alert")).toHaveTextContent("The two new passwords are not the same.");
    expect(sent).toEqual([]);
  });

  it("says the server's reason and keeps the form, then says it is changed", async () => {
    const sent = serve([400, { detail: "That is not your current password" }], [200, {}]);
    render(<ChangePasswordButton />);
    await open();
    await fill("not the old one", "a new pass phrase");
    expect(await screen.findByRole("alert")).toHaveTextContent("That is not your current password");
    await fill("the old pass phrase", "a new pass phrase");
    expect(await screen.findByRole("status")).toHaveTextContent("Your password is changed.");
    expect(screen.queryByLabelText("Current password")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(sent).toEqual([
      { current: "not the old one", new: "a new pass phrase" },
      { current: "the old pass phrase", new: "a new pass phrase" },
    ]);
    const close = screen.getByRole("button", { name: "Close" });
    await waitFor(() => expect(close).toHaveFocus());
    await userEvent.click(close);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("stays open, with one request, while the change is on its way", async () => {
    let answer: (response: Response) => void = () => {};
    const fetched = vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)));
    vi.stubGlobal("fetch", fetched);
    render(<ChangePasswordButton />);
    await open();
    await fill("the old pass phrase", "a new pass phrase");
    expect(screen.getByRole("button", { name: "Changing…" })).toBeDisabled();
    await userEvent.keyboard("{Escape}{Enter}");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(fetched).toHaveBeenCalledTimes(1);
    answer(new Response("{}", { status: 200 }));
    expect(await screen.findByRole("status")).toHaveTextContent("Your password is changed.");
  });

  it("does not count a late 401 to a request sent before the change as the end of the session", async () => {
    const late: ((response: Response) => void)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url === "/api/auth/password"
          ? Promise.resolve(new Response("{}", { status: 200 }))
          : new Promise<Response>((resolve) => late.push(resolve)),
      ),
    );
    const refuse = () => late.shift()!(new Response(JSON.stringify({ detail: "Not logged in" }), { status: 401 }));
    const ended = vi.fn();
    const stop = onLoggedOut(ended);
    try {
      const before = api.connections().catch(() => "refused");
      await api.changePassword("the old pass phrase", "a new pass phrase");
      refuse();
      expect(await before).toBe("refused");
      expect(ended).not.toHaveBeenCalled();
      // a request sent after it is about this session
      const after = api.connections().catch(() => "refused");
      refuse();
      expect(await after).toBe("refused");
      expect(ended).toHaveBeenCalledTimes(1);
    } finally {
      stop();
    }
  });
});
