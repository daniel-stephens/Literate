import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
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
    render(<Understanding slug="demo" revision={0} person="dana" />);
    expect(await screen.findByRole("heading", { name: "What the agent understood so far" })).toBeInTheDocument();
    expect(screen.getByText("Years")).toBeInTheDocument();
    expect(screen.getByText("2020 to date")).toBeInTheDocument();
    expect(screen.getByText(/The agent has what it needs/)).toBeInTheDocument();
  });

  it("quotes the person's own words under a line", async () => {
    serve({
      understanding: [
        { label: "Purpose", value: "A NIST report", quote: "It is for a NIST report" },
        { label: "Years", value: "2020 to date", quote: "" },
      ],
      ready: false,
    });
    render(<Understanding slug="demo" revision={0} person="dana" />);
    expect(await screen.findByText("“It is for a NIST report”")).toBeInTheDocument();
    expect(screen.getAllByText("In the chat")).toHaveLength(1); // no quote, no quote block
  });

  it("lets the person change a line, marks it as theirs, and sends their name", async () => {
    const sent: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "PUT") {
          const body = JSON.parse(String(init.body));
          sent.push(body);
          return new Response(
            JSON.stringify({ understanding: [{ label: body.label, value: body.value, quote: "", edited: true }] }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({ understanding: [{ label: "Purpose", value: "A blog post", quote: "a blog post" }], ready: false }),
          { status: 200 },
        );
      }),
    );
    render(<Understanding slug="demo" revision={0} person="dana" />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit Purpose" }));
    const box = screen.getByLabelText("Change Purpose");
    await userEvent.clear(box);
    await userEvent.type(box, "A NIST report");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("A NIST report")).toBeInTheDocument();
    expect(screen.getByText("You wrote this")).toBeInTheDocument();
    expect(sent).toEqual([{ by: "dana", label: "Purpose", value: "A NIST report" }]);
  });

  it("needs a name to edit", async () => {
    serve({ understanding: [{ label: "Years", value: "2020 to date" }], ready: false });
    render(<Understanding slug="demo" revision={0} person="" />);
    expect(await screen.findByText("2020 to date")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit Years" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "+ Add a line" })).not.toBeInTheDocument();
  });

  it("shows nothing before the interview, or on an older server", async () => {
    serve({ understanding: [], ready: false });
    const { container, unmount } = render(<Understanding slug="demo" revision={0} person="dana" />);
    await new Promise((r) => setTimeout(r, 0));
    expect(container).toBeEmptyDOMElement();
    unmount();
    serve({ detail: "Not Found" }, 404);
    const second = render(<Understanding slug="demo" revision={0} person="dana" />);
    await new Promise((r) => setTimeout(r, 0));
    expect(second.container).toBeEmptyDOMElement();
  });
});
