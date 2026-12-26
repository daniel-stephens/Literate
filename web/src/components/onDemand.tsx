// Page code loaded on demand (H14-3a): a page's module is fetched the first time the page is drawn,
// not with the app, so opening a review does not download the Filter queue, the Review grid, the
// Appraisal table and the report viewer before any of them is looked at.
import "./onDemand.css";
import { Component, lazy, Suspense, useEffect, useRef, useState, type ComponentType, type ReactNode } from "react";

/** A page's code could not be fetched: the connection dropped, or the app was updated after this
 * tab was opened and the file it asks for is gone. */
class LoadFailed extends Error {}

/** Shows, in the page's own place, that its code could not be fetched, so the rest of the app
 * stays on screen with whatever is typed in it. Any other error is not its business (a page's own
 * fault must not read as a loading problem) and is thrown on. */
class LoadBoundary extends Component<{ onRetry: () => void; children: ReactNode }, { error: unknown }> {
  state: { error: unknown } = { error: null };

  static getDerivedStateFromError(error: unknown): { error: unknown } {
    return { error };
  }

  render(): ReactNode {
    const { error } = this.state;
    if (error === null) return this.props.children;
    if (!(error instanceof LoadFailed)) throw error;
    return (
      <div className="load-failed" role="alert">
        <p className="error">
          This part of the page could not be loaded. The connection may have dropped, or the app was updated since you
          opened it.
        </p>
        <div className="actions">
          <button type="button" className="secondary" onClick={this.props.onRetry}>
            Try again
          </button>
          <button type="button" className="secondary" onClick={() => window.location.reload()}>
            Reload the app
          </button>
        </div>
      </div>
    );
  }
}

/** A component whose module loads the first time it is drawn. While it loads, the place it will
 * take shows the loading lines the pages use; once loaded it is drawn at once on later visits.
 * `load` is a dynamic import: `onDemand(() => import("./FilterPage"))`, or an async function that
 * picks a named export: `onDemand(async () => ({ default: (await import("./X")).Y }))`. If the
 * code cannot be fetched, the place says so and offers to try again or reload; nothing else on the
 * page is disturbed. */
export function onDemand<P extends object>(load: () => Promise<{ default: ComponentType<P> }>): ComponentType<P> {
  // `lazy` remembers a failure for good, so trying again needs a new one
  const fresh = () =>
    lazy(() =>
      load().catch((cause: unknown) => {
        throw new LoadFailed(cause instanceof Error ? cause.message : String(cause));
      }),
    );
  const now = { Loaded: fresh() };
  return function OnDemand(props: P) {
    const [attempt, setAttempt] = useState(0);
    const { Loaded } = now;
    // after Try again its button is gone: focus goes to the page's place, not to the document (#807)
    const place = useRef<HTMLDivElement>(null);
    useEffect(() => {
      if (attempt > 0) place.current?.focus();
    }, [attempt]);
    const loaded = (
      <LoadBoundary
        key={attempt}
        onRetry={() => {
          now.Loaded = fresh();
          setAttempt((n) => n + 1);
        }}
      >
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
      </LoadBoundary>
    );
    // the place is drawn only after a retry, so a page that loads the first time keeps its layout
    return attempt === 0 ? (
      loaded
    ) : (
      <div ref={place} tabIndex={-1} className="on-demand-place">
        {loaded}
      </div>
    );
  };
}
