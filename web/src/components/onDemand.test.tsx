import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Component, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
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

  describe("when the page's code cannot be fetched", () => {
    afterEach(() => vi.restoreAllMocks());

    it("says so in the page's own place, leaves the rest of the app on screen, and loads on Try again", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {}); // React reports what a boundary catches
      let gone = true; // as after a deploy: the file the tab asks for is not there
      const load = vi.fn(async () => {
        if (gone) throw new TypeError("Failed to fetch dynamically imported module");
        return { default: Page };
      });
      const Lazy = onDemand(load);
      render(
        <>
          <textarea aria-label="Unsaved note" defaultValue="typed and not saved" />
          <Lazy name="Filter" />
        </>,
      );
      const said = await screen.findByRole("alert");
      expect(said).toHaveTextContent("This part of the page could not be loaded.");
      expect(screen.getByLabelText("Unsaved note")).toHaveValue("typed and not saved"); // the app was not taken down
      expect(screen.getByRole("button", { name: "Reload the app" })).toBeInTheDocument();
      gone = false;
      await userEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByRole("heading", { name: "Page of Filter" })).toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.getByLabelText("Unsaved note")).toHaveValue("typed and not saved");
      expect(load).toHaveBeenCalledTimes(2);
      // the button that had focus is gone: focus is in the page's place, not on the document (#807)
      const place = screen.getByRole("heading", { name: "Page of Filter" }).closest(".on-demand-place");
      expect(place).not.toBeNull();
      expect(place).toHaveFocus();
    });

    it("says so again when trying again fails too", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {});
      const load = vi.fn(async (): Promise<{ default: typeof Page }> => {
        throw new Error("404");
      });
      const Lazy = onDemand(load);
      render(<Lazy name="Filter" />);
      await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
      expect(load).toHaveBeenCalledTimes(2);
    });

    it("does not report a page's own fault as a loading problem", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {});
      function Broken(): ReactNode {
        throw new Error("a bug in the page");
      }
      class Outer extends Component<{ children: ReactNode }, { message: string | null }> {
        state = { message: null as string | null };
        static getDerivedStateFromError(error: Error) {
          return { message: error.message };
        }
        render() {
          return this.state.message === null ? this.props.children : <p>caught outside: {this.state.message}</p>;
        }
      }
      const Lazy = onDemand(async () => ({ default: Broken }));
      render(
        <Outer>
          <Lazy />
        </Outer>,
      );
      expect(await screen.findByText("caught outside: a bug in the page")).toBeInTheDocument();
      expect(screen.queryByText(/could not be loaded/)).not.toBeInTheDocument();
    });
  });
});
