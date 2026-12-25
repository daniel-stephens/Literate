import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { onDemand } from "./onDemand";

function Page({ name }: { name: string }) {
  return <h2>Page of {name}</h2>;
}

describe("onDemand (H14-3a)", () => {
  it("shows the loading lines until the page's code arrives, then the page with its props", async () => {
    let arrive: (module: { default: typeof Page }) => void = () => {};
    const load = vi.fn(() => new Promise<{ default: typeof Page }>((resolve) => (arrive = resolve)));
    const Lazy = onDemand(load);
    expect(load).not.toHaveBeenCalled(); // nothing is fetched until it is drawn
    render(<Lazy name="Filter" />);
    expect(screen.getByLabelText("Loading")).toBeInTheDocument();
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
    arrive({ default: Page });
    expect(await screen.findByRole("heading", { name: "Page of Filter" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Loading")).not.toBeInTheDocument();
  });

  it("fetches the code once, however often the page is drawn", async () => {
    const load = vi.fn(async () => ({ default: Page }));
    const Lazy = onDemand(load);
    const first = render(<Lazy name="Review" />);
    await screen.findByRole("heading", { name: "Page of Review" });
    first.unmount();
    render(<Lazy name="Review again" />);
    expect(await screen.findByRole("heading", { name: "Page of Review again" })).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(1);
  });
});
