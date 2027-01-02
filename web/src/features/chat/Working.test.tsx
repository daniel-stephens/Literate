import { act, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Working, { stepLabel, waitingLine } from "./Working";

afterEach(() => {
  vi.useRealTimers();
});

describe("the chat's working bubble (#1068)", () => {
  it("names each tool as a step a person can read", () => {
    expect(stepLabel("read_protocol")).toBe("Read the protocol");
    expect(stepLabel("search_paper_text")).toBe("Searched the papers' text");
    expect(stepLabel("search_openalex")).toBe("Search openalex"); // one it has no words for
  });

  it("changes its line as the wait goes on", () => {
    expect(waitingLine(0, 0)).toBe("Reading your message…");
    expect(waitingLine(5, 0)).toBe("Thinking…");
    expect(waitingLine(5, 2)).toBe("Working on it…");
    expect(waitingLine(30, 0)).toBe("Writing the reply…");
    expect(waitingLine(90, 0)).toMatch(/^Still working/);
  });

  it("shows a turning ring, the steps taken, and moves on after a few seconds", () => {
    vi.useFakeTimers();
    render(
      <ul>
        <Working steps={["Read the protocol", "Searched the papers' text"]} />
      </ul>,
    );
    const status = screen.getByTestId("running");
    expect(status.querySelector(".chat-spinner")).not.toBeNull();
    expect(status).toHaveTextContent("Working on it…");
    const steps = screen.getByRole("list", { name: "What the agent has done so far" });
    expect(within(steps).getAllByRole("listitem").map((li) => li.textContent?.trim())).toEqual([
      "✓ Read the protocol",
      "✓ Searched the papers' text",
    ]);
    act(() => {
      vi.advanceTimersByTime(25_000);
    });
    expect(status).toHaveTextContent("Writing the reply…");
  });

  it("names a run it is given instead", () => {
    render(
      <ul>
        <Working label="Drafting the protocol…" steps={[]} />
      </ul>,
    );
    expect(screen.getByTestId("running")).toHaveTextContent("Drafting the protocol…");
    expect(screen.queryByRole("list", { name: "What the agent has done so far" })).toBeNull();
  });
});
