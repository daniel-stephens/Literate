import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { useJob } from "./useJob";

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("useJob", () => {
  it("gives up on a job it cannot reach after five tries, unless it keeps trying (#1005 R1-1)", async () => {
    vi.useFakeTimers();
    const job = vi.spyOn(api, "job").mockRejectedValue(new Error("unexpected GET"));
    const done = vi.fn();
    renderHook(() => useJob("demo", "job-6", done));
    for (let i = 0; i < 4; i += 1) await vi.advanceTimersByTimeAsync(1000);
    expect(done).not.toHaveBeenCalled(); // four failed polls: still trying
    await vi.advanceTimersByTimeAsync(1000);
    expect(done).toHaveBeenCalledWith("Lost track of the run: unexpected GET");
    expect(job).toHaveBeenCalledTimes(5);

    const patient = vi.fn();
    renderHook(() => useJob("demo", "job-7", patient, true));
    for (let i = 0; i < 8; i += 1) await vi.advanceTimersByTimeAsync(1000);
    expect(patient).not.toHaveBeenCalled();
  });
});
