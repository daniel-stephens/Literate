// Page code loaded on demand (H14-3a): a page's module is fetched the first time the page is drawn,
// not with the app, so opening a review does not download the Filter queue, the Review grid, the
// Appraisal table and the report viewer before any of them is looked at.
import { lazy, Suspense, type ComponentType } from "react";

/** A component whose module loads the first time it is drawn. While it loads, the place it will
 * take shows the loading lines the pages use; once loaded it is drawn at once on later visits.
 * `load` is a dynamic import: `onDemand(() => import("./FilterPage"))`, or with `.then` to pick a
 * named export. */
export function onDemand<P extends object>(load: () => Promise<{ default: ComponentType<P> }>): ComponentType<P> {
  const Loaded = lazy(load);
  return function OnDemand(props: P) {
    return (
      <Suspense
        fallback={
          <div className="skeleton" aria-label="Loading">
            <span />
            <span />
            <span />
          </div>
        }
      >
        <Loaded {...props} />
      </Suspense>
    );
  };
}
