import { act, renderHook } from "@testing-library/react";
import type { MouseEvent } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  legacyHashRoute,
  linkProps,
  navigate,
  parseRoute,
  routePath,
  useLegacyHashRedirect,
  useRoute,
  type Route,
} from "./routes";

beforeEach(() => {
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the route table (H14-1a)", () => {
  it("reads the home page, a review, a review's stage and the data-use page", () => {
    expect(parseRoute("/")).toEqual({ name: "home" });
    expect(parseRoute("/reviews/demo")).toEqual({ name: "review", slug: "demo", stage: null });
    expect(parseRoute("/reviews/demo/scoping")).toEqual({ name: "review", slug: "demo", stage: "scoping" });
    expect(parseRoute("/reviews/demo/done")).toEqual({ name: "review", slug: "demo", stage: "done" });
    expect(parseRoute("/data-use")).toEqual({ name: "data-use" });
  });

  it("reads a path the same with or without a trailing slash", () => {
    expect(parseRoute("")).toEqual({ name: "home" });
    expect(parseRoute("/reviews/demo/")).toEqual({ name: "review", slug: "demo", stage: null });
    expect(parseRoute("/reviews/demo/gather/")).toEqual({ name: "review", slug: "demo", stage: "gather" });
    expect(parseRoute("/data-use/")).toEqual({ name: "data-use" });
  });

  it.each([
    ["an unknown page", "/settings"],
    ["the reviews list without a review", "/reviews"],
    ["an empty slug", "/reviews//scoping"],
    ["a slug that cannot be decoded", "/reviews/%"],
    ["an unknown stage", "/reviews/demo/nowhere"],
    ["a checkpoint instead of a stage", "/reviews/demo/gather.search"],
    ["a path below a stage", "/reviews/demo/scoping/extra"],
    ["a path below the data-use page", "/data-use/more"],
  ])("answers not-found for %s and keeps the path", (_, path) => {
    expect(parseRoute(path)).toEqual({ name: "not-found", path });
  });

  it("writes each route's path", () => {
    expect(routePath({ name: "home" })).toBe("/");
    expect(routePath({ name: "review", slug: "demo", stage: null })).toBe("/reviews/demo");
    expect(routePath({ name: "review", slug: "demo", stage: "filter" })).toBe("/reviews/demo/filter");
    expect(routePath({ name: "data-use" })).toBe("/data-use");
    expect(routePath({ name: "not-found", path: "/settings" })).toBe("/settings");
  });

  it.each<Route>([
    { name: "home" },
    { name: "data-use" },
    { name: "review", slug: "demo", stage: null },
    { name: "review", slug: "demo", stage: "synthesis" },
    { name: "review", slug: "a b/c?d#e%", stage: "review" },
    { name: "not-found", path: "/reviews/demo/nowhere" },
  ])("gives the route back from its own path: %o", (route) => {
    expect(parseRoute(routePath(route))).toEqual(route);
  });

  it("encodes a slug, so it stays one part of the path", () => {
    expect(routePath({ name: "review", slug: "a b/c", stage: null })).toBe("/reviews/a%20b%2Fc");
  });
});

describe("old links (H14-1a)", () => {
  it("turns an old link's hash into the review's route", () => {
    expect(legacyHashRoute("#demo")).toEqual({ name: "review", slug: "demo", stage: null });
    expect(legacyHashRoute("#/demo")).toEqual({ name: "review", slug: "demo", stage: null });
    expect(legacyHashRoute("#a%20b")).toEqual({ name: "review", slug: "a b", stage: null });
  });

  it("gives nothing for an empty or malformed hash", () => {
    expect(legacyHashRoute("")).toBeNull();
    expect(legacyHashRoute("#")).toBeNull();
    expect(legacyHashRoute("#/")).toBeNull();
    expect(legacyHashRoute("#%")).toBeNull();
  });
});

describe("moving between routes (H14-1a)", () => {
  it("changes the address without a page load and adds a history entry", () => {
    const push = vi.spyOn(window.history, "pushState");
    navigate({ name: "review", slug: "demo", stage: "scoping" });
    expect(window.location.pathname).toBe("/reviews/demo/scoping");
    expect(push).toHaveBeenCalledTimes(1);
  });

  it("replaces the current history entry when asked", () => {
    const push = vi.spyOn(window.history, "pushState");
    const replace = vi.spyOn(window.history, "replaceState");
    navigate({ name: "review", slug: "demo", stage: null }, { replace: true });
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(replace).toHaveBeenCalledTimes(1);
    expect(push).not.toHaveBeenCalled();
  });

  it("does nothing when the address is already that route", () => {
    navigate({ name: "review", slug: "demo", stage: null });
    const push = vi.spyOn(window.history, "pushState");
    const listener = vi.fn();
    const { result } = renderHook(() => {
      listener();
      return useRoute();
    });
    const renders = listener.mock.calls.length;
    act(() => navigate({ name: "review", slug: "demo", stage: null }));
    expect(push).not.toHaveBeenCalled();
    expect(listener).toHaveBeenCalledTimes(renders);
    expect(result.current).toEqual({ name: "review", slug: "demo", stage: null });
  });

  it("drops an old link's hash when it opens the review", () => {
    window.history.replaceState(null, "", "/#demo");
    navigate(legacyHashRoute(window.location.hash)!, { replace: true });
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(window.location.hash).toBe("");
  });

  it("gives the current route and follows navigate", () => {
    const { result } = renderHook(() => useRoute());
    expect(result.current).toEqual({ name: "home" });
    act(() => navigate({ name: "review", slug: "demo", stage: "gather" }));
    expect(result.current).toEqual({ name: "review", slug: "demo", stage: "gather" });
    act(() => navigate({ name: "home" }));
    expect(result.current).toEqual({ name: "home" });
  });

  it("follows Back and Forward", () => {
    const { result } = renderHook(() => useRoute());
    act(() => navigate({ name: "review", slug: "demo", stage: null }));
    // jsdom's history.back() is asynchronous; what the browser does is change the address, then popstate
    act(() => {
      window.history.replaceState(null, "", "/");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current).toEqual({ name: "home" });
  });

  it("keeps the same route object while the address does not change", () => {
    navigate({ name: "review", slug: "demo", stage: null });
    const { result, rerender } = renderHook(() => useRoute());
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
  });

  it("stops listening when the page that reads the route is gone", () => {
    const remove = vi.spyOn(window, "removeEventListener");
    const { unmount } = renderHook(() => useRoute());
    unmount();
    expect(remove.mock.calls.map(([type]) => type)).toContain("popstate");
  });
});

describe("an old link's hash (H14-1b)", () => {
  it("is dropped when navigate goes to the path the address already has", () => {
    window.history.replaceState(null, "", "/#demo");
    navigate({ name: "home" });
    expect(window.location.pathname).toBe("/");
    expect(window.location.hash).toBe("");
  });

  it("is turned into the review's address before anything shows, replacing the old entry", () => {
    window.history.replaceState(null, "", "/#demo");
    const replace = vi.spyOn(window.history, "replaceState");
    renderHook(() => useLegacyHashRedirect());
    expect(window.location.pathname).toBe("/reviews/demo");
    expect(window.location.hash).toBe("");
    expect(replace).toHaveBeenCalledTimes(1);
  });

  it("is followed when it changes later", async () => {
    renderHook(() => useLegacyHashRedirect());
    act(() => {
      window.location.hash = "#demo";
    });
    await vi.waitFor(() => expect(window.location.pathname).toBe("/reviews/demo"));
  });

  it("is left alone when it names nothing, or when the page is not the home page", () => {
    window.history.replaceState(null, "", "/#%");
    renderHook(() => useLegacyHashRedirect());
    expect(window.location.pathname).toBe("/");
    expect(window.location.hash).toBe("#%");
    window.history.replaceState(null, "", "/reviews/other#demo");
    renderHook(() => useLegacyHashRedirect());
    expect(window.location.pathname).toBe("/reviews/other");
  });
});

describe("links (H14-1a)", () => {
  function click(over: Partial<MouseEvent<HTMLAnchorElement>> = {}) {
    const event = {
      button: 0,
      metaKey: false,
      ctrlKey: false,
      shiftKey: false,
      altKey: false,
      defaultPrevented: false,
      preventDefault: vi.fn(),
      ...over,
    };
    return event as unknown as MouseEvent<HTMLAnchorElement> & { preventDefault: ReturnType<typeof vi.fn> };
  }
  const demo: Route = { name: "review", slug: "demo", stage: "filter" };

  it("gives a link its address", () => {
    expect(linkProps(demo).href).toBe("/reviews/demo/filter");
  });

  it("navigates in the page on a plain click", () => {
    const event = click();
    linkProps(demo).onClick(event);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(window.location.pathname).toBe("/reviews/demo/filter");
  });

  it.each([
    ["the Command key", { metaKey: true }],
    ["the Control key", { ctrlKey: true }],
    ["the Shift key", { shiftKey: true }],
    ["the Alt key", { altKey: true }],
    ["the middle button", { button: 1 }],
    ["a handler that already took the click", { defaultPrevented: true }],
  ])("leaves a click with %s to the browser", (_, over) => {
    const event = click(over);
    linkProps(demo).onClick(event);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(window.location.pathname).toBe("/");
  });
});
