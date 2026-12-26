import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { piecesOf, useVisibleRows, visibleRange } from "./visibleRows";

describe("visibleRange (H14-3b)", () => {
  it("takes the rows in view and some either side, and leaves room for the rest", () => {
    // 1,000 rows of 40px; the list starts 4,000px above the view's top, which is 800px high
    expect(visibleRange(1000, 40, -4000, 800, 10)).toEqual({ start: 90, end: 130, before: 3600, after: 870 * 40 });
  });

  it("stays within the list at its two ends", () => {
    expect(visibleRange(1000, 40, 300, 800, 10)).toMatchObject({ start: 0, end: 23, before: 0 });
    expect(visibleRange(50, 40, -10_000, 800, 10)).toMatchObject({ start: 50, end: 50, after: 0 });
  });
});

describe("piecesOf (H14-3b)", () => {
  it("keeps a row outside the window drawn in its place, the room around it split", () => {
    expect(piecesOf({ start: 10, end: 12, before: 0, after: 0 }, 20, 40, 3)).toEqual([
      { room: 120, key: "before-kept" },
      { row: 3 },
      { room: 240, key: "before" },
      { row: 10 },
      { row: 11 },
      { room: 320, key: "after" },
    ]);
    expect(piecesOf({ start: 0, end: 2, before: 0, after: 0 }, 5, 40, 4)).toEqual([
      { row: 0 },
      { row: 1 },
      { room: 80, key: "after" },
      { row: 4 },
    ]);
  });
});

function List({ count, keep = -1 }: { count: number; keep?: number }) {
  const { ref, pieces } = useVisibleRows(count, { rowHeight: 40, from: 100, overscan: 5, keep });
  return (
    <ul ref={ref as React.RefObject<HTMLUListElement>} aria-label="Rows">
      {pieces.map((piece) =>
        "row" in piece ? (
          <li key={piece.row}>Row {piece.row}</li>
        ) : (
          <li key={piece.key} data-spacer="true" style={{ height: piece.room }} aria-hidden="true" />
        ),
      )}
    </ul>
  );
}

const drawn = () => screen.queryAllByText(/^Row \d+$/).map((li) => Number(li.textContent!.slice(4)));

describe("useVisibleRows (H14-3b)", () => {
  afterEach(() => vi.restoreAllMocks());

  it("draws a short list whole", () => {
    render(<List count={100} />);
    expect(drawn()).toHaveLength(100);
    expect(document.querySelector("[data-spacer]")).toBeNull();
  });

  it("draws only the rows near the view of a long list, and follows the scroll", async () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(400);
    let top = 0; // where the list is, from the top of the view
    vi.spyOn(HTMLUListElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ top }) as DOMRect);
    render(<List count={2000} />);
    expect(drawn()).toEqual(Array.from({ length: 15 }, (_, i) => i)); // 400 / 40 = 10 in view, 5 more below
    top = -40 * 1000; // scrolled to row 1,000
    await act(async () => {
      document.dispatchEvent(new Event("scroll"));
      await new Promise((done) => requestAnimationFrame(() => done(null)));
    });
    expect(drawn()[0]).toBe(995);
    expect(drawn().at(-1)).toBe(1014);
    const [before, after] = Array.from(document.querySelectorAll<HTMLElement>("[data-spacer]"));
    expect(before.style.height).toBe(`${995 * 40}px`);
    expect(after.style.height).toBe(`${(2000 - 1015) * 40}px`);
  });

  it("follows a list that scrolls itself, as the screening queue does", async () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(10_000); // the window is not what scrolls
    render(<List count={2000} />);
    const list = screen.getByRole("list", { name: "Rows" });
    list.style.overflowY = "auto";
    Object.defineProperty(list, "clientHeight", { configurable: true, value: 400 });
    Object.defineProperty(list, "scrollHeight", { configurable: true, value: 80_000 });
    list.scrollTop = 40 * 500;
    await act(async () => {
      list.dispatchEvent(new Event("scroll")); // does not bubble: caught on its way down
      await new Promise((done) => requestAnimationFrame(() => done(null)));
    });
    expect(drawn()[0]).toBe(495);
    expect(drawn().at(-1)).toBe(514);
  });

  it("measures the rows' height from the window's rows, not from a kept row drawn away from them", () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(400);
    vi.spyOn(HTMLUListElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ top: 0 }) as DOMRect);
    // each row is 40px, laid out where it would be: a kept row at 1500 sits 60,000px down
    vi.spyOn(HTMLLIElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLLIElement) {
      const at = Number(this.textContent?.slice(4) ?? 0) * 40;
      return { top: at, bottom: at + 40, height: 40 } as DOMRect;
    });
    render(<List count={2000} keep={1500} />);
    // measured over the window's rows: 40px, so the room before the kept row is 1500 rows of it
    const spacers = Array.from(document.querySelectorAll<HTMLElement>("[data-spacer]"));
    expect(spacers.map((s) => s.style.height)).toEqual([`${(1500 - 15) * 40}px`, `${(2000 - 1501) * 40}px`]);
  });

  it("keeps the kept row drawn wherever the view is", () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(400);
    vi.spyOn(HTMLUListElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ top: 0 }) as DOMRect);
    render(<List count={2000} keep={1500} />);
    expect(drawn()).toContain(1500);
    expect(drawn()).toContain(0);
    expect(drawn()).not.toContain(800);
  });
});
