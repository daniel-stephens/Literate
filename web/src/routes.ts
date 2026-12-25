// The web UI's routes (H14-1a): the one table of its pages and their addresses, and the few
// functions that read and change the address. No router library: four routes on the browser's
// History API do not need one (AGENTS §4, decisions/589.md). `App.tsx` and `main.tsx` render the
// page of the current route (H14-1b).
//
//   /                          all reviews
//   /reviews/<slug>            a review, at the stage it is at
//   /reviews/<slug>/<stage>    a review, showing <stage> (an id of STAGES, or "done")
//   /reviews/<slug>/protocol   the review's protocol: its versions and what was done under each
//   /data-use                  where your papers go
//   /#<slug>                   an old link, read by legacyHashRoute
//
// /api, /admin and /static belong to the server; it answers index.html for every other path.
import { useMemo, useSyncExternalStore, type MouseEvent } from "react";
import { STAGES } from "./stages";

/** A page of the web UI. `stage: null` is the stage the review is at; `not-found` keeps the
 * path that matched nothing, so the page can say what was not found. */
export type Route =
  | { name: "home" }
  | { name: "review"; slug: string; stage: string | null }
  | { name: "protocol"; slug: string }
  | { name: "data-use" }
  | { name: "not-found"; path: string };

/** The address of the page that says where the papers go (`DataUse.tsx`). */
export const DATA_USE_PATH = "/data-use";

const REVIEWS = "reviews";
/** The page of a review's protocol (H13-7b): `/reviews/<slug>/protocol`. */
const PROTOCOL = "protocol";

/** Stages an address may name. Whether a review's type uses the stage, or has reached it, is for
 * the page to decide: it has the review's status, the address does not. */
const STAGE_IDS: ReadonlySet<string> = new Set([...STAGES.map((stage) => stage.id), "done"]);

/** Fired on `window` after `navigate` changes the address; the browser fires `popstate` only for
 * Back and Forward. */
const NAVIGATED = "literate:navigated";

function decode(part: string): string | null {
  try {
    return decodeURIComponent(part);
  } catch {
    return null; // a malformed escape, e.g. "%"
  }
}

/** The route of a path (`window.location.pathname`). A trailing slash makes no difference. */
export function parseRoute(pathname: string): Route {
  const notFound: Route = { name: "not-found", path: pathname };
  const path = pathname.replace(/^\//, "").replace(/\/$/, "");
  if (path === "") return { name: "home" };
  if (`/${path}` === DATA_USE_PATH) return { name: "data-use" };
  const [first, rawSlug, stage, ...rest] = path.split("/");
  if (first !== REVIEWS || rawSlug === undefined || rest.length > 0) return notFound;
  const slug = decode(rawSlug);
  if (slug === null || slug === "") return notFound;
  if (stage === undefined) return { name: "review", slug, stage: null };
  if (stage === PROTOCOL) return { name: "protocol", slug }; // before the stage ids: no stage has this name
  return STAGE_IDS.has(stage) ? { name: "review", slug, stage } : notFound;
}

/** The path of a route: `parseRoute(routePath(route))` gives the route back. A `not-found` route
 * only ever comes from `parseRoute`, so its path is written as it was read. */
export function routePath(route: Route): string {
  switch (route.name) {
    case "home":
      return "/";
    case "data-use":
      return DATA_USE_PATH;
    case "not-found":
      return route.path;
    case "protocol":
      return `/${REVIEWS}/${encodeURIComponent(route.slug)}/${PROTOCOL}`;
    case "review": {
      const review = `/${REVIEWS}/${encodeURIComponent(route.slug)}`;
      return route.stage === null ? review : `${review}/${route.stage}`;
    }
  }
}

/** The review an old link names (`/#demo`, from before the routes), or `null` when the hash
 * names none. Only the home page's hash is an old link; the caller checks the path. */
export function legacyHashRoute(hash: string): Route | null {
  const slug = decode(hash.replace(/^#\/?/, ""));
  return slug === null || slug === "" ? null : { name: "review", slug, stage: null };
}

/** Go to `to` without loading the page: a new history entry, or with `replace` the current one
 * rewritten (a redirect, so Back does not return to it). Nothing happens when the address is
 * already `to`; an address with a hash (an old link, `/#demo`) is never `to`, so going to the
 * home page from one clears the hash. */
export function navigate(to: Route, options: { replace?: boolean } = {}): void {
  const path = routePath(to);
  if (path === window.location.pathname + window.location.hash) return;
  if (options.replace) window.history.replaceState(null, "", path);
  else window.history.pushState(null, "", path);
  window.dispatchEvent(new Event(NAVIGATED));
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  window.addEventListener(NAVIGATED, onChange);
  return () => {
    window.removeEventListener("popstate", onChange);
    window.removeEventListener(NAVIGATED, onChange);
  };
}

/** The route of the current address. The component renders again on `navigate`, Back and
 * Forward; the route is the same object until the address changes. */
export function useRoute(): Route {
  const pathname = useSyncExternalStore(subscribe, () => window.location.pathname);
  return useMemo(() => parseRoute(pathname), [pathname]);
}

/** The `href` and `onClick` of a link to `to` (`<a {...linkProps(to)}>`): a plain click
 * navigates in the page; a click with a modifier key or another mouse button is left to the
 * browser, so the route opens in a new tab or window. */
export function linkProps(to: Route): {
  href: string;
  onClick: (event: MouseEvent<HTMLAnchorElement>) => void;
} {
  return {
    href: routePath(to),
    onClick: (event) => {
      const plain = event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
      if (event.defaultPrevented || !plain) return;
      event.preventDefault();
      navigate(to);
    },
  };
}
