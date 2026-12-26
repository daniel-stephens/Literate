// Registration, funding and competing interests on a systematic review's Synthesis page (H8-13).
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReportingDetails from "./ReportingDetails";
import { CanWrite } from "../../access";

type Call = { method: string; path: string; body: unknown };

function server(stored: unknown, refuse?: string) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(init.body as string) : undefined;
      calls.push({ method, path: url.replace(/^\/api/, ""), body });
      if (method === "PUT" && refuse) return new Response(JSON.stringify({ detail: refuse }), { status: 422 });
      const details = { ...((body ?? stored) as Record<string, unknown>) };
      delete details.by;
      return new Response(JSON.stringify(method === "PUT" ? details : stored), { status: 200 });
    }),
  );
  return calls;
}

const NONE = { registration: null, funding: null, competing_interests: null };

afterEach(() => vi.unstubAllGlobals());

describe("ReportingDetails", () => {
  it("tells a read-only member, who has a name, that their role is read-only, not to enter a name (#572)", async () => {
    server(NONE);
    render(
      <CanWrite.Provider value={false}>
        <ReportingDetails slug="demo" person="dana" />
      </CanWrite.Provider>,
    );
    expect(await screen.findByText("Your role in this review is read-only, so you cannot record these.")).toBeInTheDocument();
    expect(screen.queryByText(/Enter your name/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("folds to one line after sign-off while nothing is on record, and shows the form once something is", async () => {
    const calls = server(NONE);
    render(<ReportingDetails slug="demo" person="dana" folded />);
    const line = await screen.findByText("Add registration and funding");
    expect(screen.getByLabelText("Funding")).not.toBeVisible(); // the fields are behind the line
    await userEvent.click(line);
    expect(screen.getByLabelText("Funding")).toBeVisible();
    await userEvent.type(screen.getByLabelText("Funding"), "NIST internal");
    const save = screen.getByRole("button", { name: "Save" });
    await userEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    // saved: the form stays as it was drawn, open behind its line, so keyboard focus is not lost
    // by a remount (#780); on the next load it shows open, with no line
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBe(save));
    expect(screen.getByLabelText("Funding")).toHaveValue("NIST internal");
    expect(screen.getByLabelText("Funding")).toBeVisible();
    expect(save).toHaveFocus();
  });

  it("does not fold a recorded statement that the review is not registered", async () => {
    // the statement is a recorded detail like the others (#747 met the fold of #779's lane)
    server({ ...NONE, not_registered: true });
    render(<ReportingDetails slug="demo" person="dana" folded />);
    expect(await screen.findByRole("checkbox", { name: /This review is not registered/ })).toBeChecked();
    expect(screen.queryByText("Add registration and funding")).not.toBeInTheDocument();
  });

  it("does not fold what is already on record, and does not fold before sign-off", async () => {
    server({ registration: null, funding: "A grant", competing_interests: null });
    const first = render(<ReportingDetails slug="demo" person="dana" folded />);
    expect(await screen.findByLabelText("Funding")).toHaveValue("A grant");
    expect(screen.queryByText("Add registration and funding")).not.toBeInTheDocument();
    first.unmount();
    server(NONE);
    render(<ReportingDetails slug="demo" person="dana" />);
    expect(await screen.findByLabelText("Funding")).toBeVisible();
    expect(screen.queryByText("Add registration and funding")).not.toBeInTheDocument();
  });

  it("records the registration, funding and competing interests by name", async () => {
    const calls = server(NONE);
    render(<ReportingDetails slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Registry"), "OSF Registries");
    await userEvent.type(screen.getByLabelText("Registration number"), "10.17605/OSF.IO/ABCDE");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled(); // a registration needs its date too
    await userEvent.type(screen.getByLabelText("Registered on"), "2026-11-02");
    await userEvent.type(screen.getByLabelText("Funding"), "NIST");
    await userEvent.type(screen.getByLabelText("Competing interests"), "None declared.");
    await userEvent.click(save);
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const put = calls.find((c) => c.method === "PUT");
    expect(put).toEqual({
      method: "PUT",
      path: "/projects/demo/reporting",
      body: {
        by: "dana",
        registration: { registry: "OSF Registries", id: "10.17605/OSF.IO/ABCDE", registered_on: "2026-11-02" },
        not_registered: false,
        funding: "NIST",
        competing_interests: "None declared.",
      },
    });
  });

  it("records that the review is not registered, with the registration fields set aside (#747)", async () => {
    const calls = server(NONE);
    render(<ReportingDetails slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Registry"), "OSF"); // half a registration
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: /This review is not registered/ }));
    expect(screen.getByLabelText("Registry")).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      by: "dana",
      registration: null,
      not_registered: true,
      funding: "",
      competing_interests: "",
    });
    expect(screen.getByRole("checkbox", { name: /This review is not registered/ })).toBeChecked();
  });

  it("shows a recorded statement as ticked", async () => {
    server({ ...NONE, not_registered: true });
    render(<ReportingDetails slug="demo" person="dana" />);
    expect(await screen.findByRole("checkbox", { name: /This review is not registered/ })).toBeChecked();
  });

  it("shows what is on record, clears an empty registration and says why a save was refused", async () => {
    const calls = server(
      { registration: { registry: "PROSPERO", id: "CRD42", registered_on: "2026-01-05" }, funding: "None", competing_interests: null },
      "recording the reporting details needs a human id",
    );
    render(<ReportingDetails slug="demo" person="dana" />);
    const registry = await screen.findByLabelText("Registry");
    expect(registry).toHaveValue("PROSPERO");
    for (const label of ["Registry", "Registration number", "Registered on"]) await userEvent.clear(screen.getByLabelText(label));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("needs a human id");
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({ registration: null, funding: "None" }));
  });

  it("keeps Save enabled and focused while saving, and a second press sends nothing (#780)", async () => {
    const calls = server(NONE);
    const base = vi.mocked(fetch).getMockImplementation()!;
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (init?.method === "PUT") await held; // the save is still going
      return base(url, init);
    });
    render(<ReportingDetails slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Funding"), "NIST internal");
    const save = screen.getByRole("button", { name: "Save" });
    save.focus();
    await userEvent.keyboard("{Enter}");
    // saving: not disabled (focus stays on it in a browser), said to be unavailable, and inert
    expect(save).not.toBeDisabled();
    expect(save).toHaveAttribute("aria-disabled", "true");
    expect(save).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    release();
    await waitFor(() => expect(save).toHaveAttribute("aria-disabled", "false"));
    expect(calls.filter((c) => c.method === "PUT")).toHaveLength(1);
    expect(save).toHaveFocus();
  });

  it("does not fold what was saved before sign-off when the review is signed off (#780)", async () => {
    const calls = server(NONE);
    const view = render(<ReportingDetails slug="demo" person="dana" />);
    await userEvent.type(await screen.findByLabelText("Funding"), "NIST internal");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toHaveAttribute("aria-disabled", "false"));
    view.rerender(<ReportingDetails slug="demo" person="dana" folded />); // the report is approved
    expect(screen.queryByText("Add registration and funding")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Funding")).toBeVisible();
  });
});
