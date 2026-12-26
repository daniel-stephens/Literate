import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useLoadOrder } from "./useLoadOrder";

describe("useLoadOrder (#887)", () => {
  it("takes an answer unless a later load's was taken, once each", () => {
    const { result } = renderHook(() => useLoadOrder());
    const one = result.current.start("a");
    const two = result.current.start("a");
    const three = result.current.start("a");
    expect([one.seq, two.seq, three.seq, result.current.started()]).toEqual([1, 2, 3, 3]);
    expect(two.take()).toBe(true); // while three still runs
    expect(two.take()).toBe(false); // an answer is taken once
    expect(one.take()).toBe(false); // older than the one shown
    expect(three.take()).toBe(true);
  });

  it("drops the loads of another scope, and every load once the component is gone", () => {
    const { result, unmount } = renderHook(() => useLoadOrder());
    const old = result.current.start("a");
    const fresh = result.current.start("b");
    expect(fresh.seq).toBe(1);
    expect(old.take()).toBe(false);
    const late = result.current.start("b");
    unmount();
    expect(late.take()).toBe(false);
  });

  it("is the same object on every render", () => {
    const { result, rerender } = renderHook(() => useLoadOrder());
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
  });
});
