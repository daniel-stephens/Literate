import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CanWrite } from "../../access";
import Understanding from "./Understanding";

function serve(body: unknown, status = 200) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("Understanding", () => {
  it("lists what the agent understood and says when it can draft", async () => {
    serve({ understanding: [{ label: "Years", value: "2020 to date" }], ready: true });
    render(<Understanding slug="demo" revision={0} />);
    expect(await screen.findByRole("heading", { name: "What the agent understood so far" })).toBeInTheDocument();
    expect(screen.getByText("Years")).toBeInTheDocument();
    expect(screen.getByText("2020 to date")).toBeInTheDocument();
    expect(screen.getByText(/The agent has what it needs/)).toBeInTheDocument();
  });

  it("shows nothing before the interview, or on an older server", async () => {
    serve({ understanding: [], ready: false });
    const { container, unmount } = render(<Understanding slug="demo" revision={0} />);
    await new Promise((r) => setTimeout(r, 0));
    expect(container).toBeEmptyDOMElement();
    unmount();
    serve({ detail: "Not Found" }, 404);
    const second = render(<Understanding slug="demo" revision={0} />);
    await new Promise((r) => setTimeout(r, 0));
    expect(second.container).toBeEmptyDOMElement();
  });
});

// ---- H9-1d6: quotes, and the person's own edits of a line -----------------------------------------

type Line = { label: string; value: string; quote?: string; edited?: boolean };
let lines: Line[] = [];
let writes: { label: string; value: string; by: string }[] = [];
let refusal: string | null = null;

function serveSummary() {
  writes = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if ((init?.method ?? "GET") === "PUT") {
        const body = JSON.parse(String(init?.body));
        writes.push(body);
        if (refusal) return json({ detail: refusal }, 422);
        const rest = lines.filter((line) => line.label !== body.label);
        const at = lines.findIndex((line) => line.label === body.label);
        const mine = { label: body.label, value: body.value, quote: "", edited: true };
        lines = body.value === "" ? rest : at < 0 ? [...lines, mine] : lines.map((line, i) => (i === at ? mine : line));
        return json({ understanding: lines });
      }
      expect(url).toBe("/api/projects/demo/checkpoints/scoping/understanding");
      return json({ understanding: lines, ready: false, pending: false });
    }),
  );
}

const row = (label: string) => screen.getByText(label, { selector: "dt" }).parentElement as HTMLElement;

describe("Understanding, with the person's words and edits (H9-1d6)", () => {
  it("shows a line's quote and that the person wrote it, and nothing extra otherwise", async () => {
    lines = [
      { label: "Purpose", value: "A NIST report", quote: "for a NIST report", edited: false },
      { label: "Years", value: "2020 on", quote: "", edited: true },
      { label: "Audience", value: "Policy staff" },
    ];
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await screen.findByText("A NIST report");
    expect(row("Purpose")).toHaveTextContent("You said: “for a NIST report”");
    expect(row("Purpose")).not.toHaveTextContent("You wrote this");
    expect(row("Years")).toHaveTextContent("You wrote this");
    expect(row("Years")).not.toHaveTextContent("You said");
    expect(row("Audience")).not.toHaveTextContent(/You said|You wrote this/);
  });

  it("changes a line in the person's name and shows it as theirs", async () => {
    lines = [{ label: "Purpose", value: "A blog post", quote: "a blog post" }];
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit Purpose" }));
    const box = screen.getByRole("textbox", { name: "Purpose" });
    expect(box).toHaveValue("A blog post");
    await userEvent.clear(box);
    await userEvent.type(box, "A NIST report{Enter}");
    expect(await screen.findByText("A NIST report")).toBeInTheDocument();
    expect(writes).toEqual([{ by: "dana", label: "Purpose", value: "A NIST report" }]);
    expect(row("Purpose")).toHaveTextContent("You wrote this");
    expect(screen.queryByRole("form", { name: "Change Purpose" })).not.toBeInTheDocument();
  });

  it("removes a line and adds one", async () => {
    lines = [
      { label: "Purpose", value: "A blog post" },
      { label: "Years", value: "2020 on" },
    ];
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove Years" }));
    await vi.waitFor(() => expect(screen.queryByText("2020 on")).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Add a line" }));
    const form = screen.getByRole("form", { name: "Add a line" });
    expect(within(form).getByRole("button", { name: "Add" })).toBeDisabled(); // nothing typed yet
    await userEvent.type(within(form).getByRole("textbox", { name: "What it is about" }), "Audience");
    await userEvent.type(within(form).getByRole("textbox", { name: "What you want" }), "Policy staff");
    await userEvent.click(within(form).getByRole("button", { name: "Add" }));
    expect(await screen.findByText("Policy staff")).toBeInTheDocument();
    expect(writes).toEqual([
      { by: "dana", label: "Years", value: "" },
      { by: "dana", label: "Audience", value: "Policy staff" },
    ]);
  });

  it("shows a refusal and keeps what was typed; Cancel sends nothing", async () => {
    lines = [{ label: "Purpose", value: "A blog post" }];
    refusal = "the summary can be edited only during the scoping interview";
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit Purpose" }));
    const box = screen.getByRole("textbox", { name: "Purpose" });
    await userEvent.type(box, " for NIST{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("only during the scoping interview");
    expect(screen.getByRole("textbox", { name: "Purpose" })).toHaveValue("A blog post for NIST");
    refusal = null;
    const sent = writes.length;
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(writes).toHaveLength(sent);
    expect(screen.getByText("A blog post")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument(); // the refusal goes with its form
  });

  it("gives the buttons back when the agent renames the line being edited", async () => {
    lines = [{ label: "Purpose", value: "A blog post" }];
    serveSummary();
    const { rerender } = render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit Purpose" }));
    lines = [{ label: "Aim", value: "A blog post" }];
    rerender(<Understanding slug="demo" revision={1} person="dana" />);
    expect(await screen.findByRole("button", { name: "Edit Aim" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a line" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("keeps Add a line after the last line is removed, and refuses a label already listed", async () => {
    lines = [{ label: "Purpose", value: "A blog post" }];
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Add a line" }));
    await userEvent.type(screen.getByRole("textbox", { name: "What it is about" }), "purpose");
    await userEvent.type(screen.getByRole("textbox", { name: "What you want" }), "A paper");
    expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();
    expect(screen.getByText(/already has a line “purpose”/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove Purpose" }));
    expect(await screen.findByRole("button", { name: "Add a line" })).toBeInTheDocument();
    expect(screen.queryByText("A blog post")).not.toBeInTheDocument();
  });

  it("offers no edits without a name, or to a read-only member", async () => {
    lines = [{ label: "Purpose", value: "A blog post" }];
    serveSummary();
    const { unmount } = render(<Understanding slug="demo" revision={0} />);
    await screen.findByText("A blog post");
    expect(screen.queryByRole("button", { name: /Edit|Remove|Add a line/ })).not.toBeInTheDocument();
    expect(screen.getByText(/Not right\? Say so in the chat/)).toBeInTheDocument();
    unmount();
    render(
      <CanWrite.Provider value={false}>
        <Understanding slug="demo" revision={0} person="rita" />
      </CanWrite.Provider>,
    );
    await screen.findByText("A blog post");
    expect(screen.queryByRole("button", { name: /Edit|Remove|Add a line/ })).not.toBeInTheDocument();
  });

  it("offers no further line once the summary is full", async () => {
    lines = Array.from({ length: 12 }, (_, i) => ({ label: `Line ${i}`, value: "x" }));
    serveSummary();
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await screen.findByText("Line 11");
    expect(screen.queryByRole("button", { name: "Add a line" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit Line 3" })).toBeInTheDocument();
  });
});
