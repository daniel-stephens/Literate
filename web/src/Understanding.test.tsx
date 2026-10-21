import { render, screen } from "@testing-library/react";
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
