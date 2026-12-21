// Directions a review could take (H1-6), for someone who does not yet know what they want. Each
// card shows a review question, what it would find, who it helps and how wide it is, with a pilot
// search: a rough paper count and example papers (open one in the viewer). "Draft this" starts the
// scoping draft from that direction; nothing is drafted until the person picks one.
import { useEffect, useState } from "react";
import { api, type Directions, type Paper } from "./api";
import PaperViewer from "./PaperViewer";
import { useJob } from "./useJob";
import { connectorLabel } from "./reviewConfig";

interface Props {
  slug: string;
  person: string;
  /** Reloads when anything is recorded in the project. */
  revision: number;
  /** Whether a draft can start now (scoping is not awaiting review or approved). */
  canDraft: boolean;
  /** Fold the cards away, for when a draft is already on the page. */
  folded: boolean;
  onStarted: (message: string) => void;
  onError: (message: string) => void;
}

const SCOPE_LABEL = { narrow: "Narrow", medium: "Medium", broad: "Broad" } as const;

export default function DirectionCards({ slug, person, revision, canDraft, folded, onStarted, onError }: Props) {
  const [found, setFound] = useState<Directions | null>(null);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<Paper | null>(null);
  const [job, setJob] = useState<{ id: string; what: string } | null>(null);
  // the directions the person minimized (their version): they stay minimized across reloads, and a
  // new explore (a new version) shows again
  const [hidden, setHidden] = useState<{ slug: string; version: string | null } | null>(null);
  const hiddenVersion = hidden?.slug === slug ? hidden.version : readHidden(slug);
  const named = person.trim() !== "";

  // a failed explore leaves the stage as it was, so only the job says why: report it
  useJob(slug, job?.id ?? null, (message) => {
    if (message) onError(`${job?.what ?? "The run"} failed: ${message.replace(/^The run stopped: /, "")}`);
    setJob(null);
  });

  useEffect(() => {
    let current = true;
    api
      .directions(slug)
      .then((loaded) => {
        if (current && Array.isArray(loaded?.directions)) setFound(loaded);
      })
      .catch(() => {}); // an older server: no directions to show
    return () => {
      current = false;
    };
  }, [slug, revision]);

  async function explore() {
    setBusy(true);
    try {
      const started = await api.explore(slug, "");
      setJob({ id: started.job_id, what: "Exploring directions" });
      onStarted("Exploring directions. They show up here in a moment.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function draft(id: string, title: string) {
    setBusy(true);
    try {
      const started = await api.draftDirection(slug, id);
      setJob({ id: started.job_id, what: `Drafting "${title}"` });
      onStarted(`Drafting the protocol for "${title}".`);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (found === null) return null;
  if (found.version === null) {
    if (folded) return null;
    return (
      <section className="explore-invite">
        <div>
          <h2>Not sure what to review yet?</h2>
          <p className="hint">
            The agent can suggest a few directions the review could take, each with its question, what it would
            cover and who it would help. Say what interests you in the chat and press <strong>Explore</strong>, or
            start from the project brief alone.
          </p>
        </div>
        <button type="button" className="secondary" disabled={busy || job !== null} onClick={() => void explore()}>
          Explore directions
        </button>
      </section>
    );
  }

  const cards = (
    <ul className="direction-cards">
      {found.directions.map((d) => (
        <li key={d.id} className="direction">
          <div className="direction-head">
            <strong>{d.title}</strong>
            <span className={`chip scope-${d.scope}`}>{SCOPE_LABEL[d.scope]}</span>
          </div>
          <p className="question">{d.review_question}</p>
          <dl>
            <dt>Finds</dt>
            <dd>{d.finds}</dd>
            <dt>Helps</dt>
            <dd>{d.helps}</dd>
          </dl>
          <div className="pilot">
            {d.pilot?.total != null ? (
              <p>
                <strong>~{d.pilot.total.toLocaleString()}</strong> papers on {connectorLabel(d.pilot.database ?? "")}{" "}
                <span className="hint">for “{d.query}”</span>
              </p>
            ) : (
              pilotNote(d.pilot?.reason ?? null) && <p className="hint">{pilotNote(d.pilot?.reason ?? null)}</p>
            )}
            {d.pilot && d.pilot.examples.length > 0 && (
              <ul className="examples">
                {d.pilot.examples.map((e) => (
                  <li key={e.id}>
                    <button
                      type="button"
                      className="link paper-link"
                      onClick={() => setViewing({ ...e, source: d.pilot?.database ?? undefined })}
                    >
                      {e.title}
                    </button>
                    {e.year ? <span className="hint"> · {e.year}</span> : null}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <button
            type="button"
            disabled={!canDraft || !named || busy || job !== null}
            title={!canDraft ? "Send the current draft back first" : !named ? "Enter your name above" : undefined}
            onClick={() => void draft(d.id, d.title)}
          >
            Draft this
          </button>
        </li>
      ))}
    </ul>
  );

  function hide(version: string | null) {
    setHidden({ slug, version });
    try {
      if (version === null) localStorage.removeItem(hiddenKey(slug));
      else localStorage.setItem(hiddenKey(slug), version);
    } catch {
      // storage unavailable: they stay minimized until the page reloads
    }
  }

  const count = found.directions.length;
  if (!folded && hiddenVersion === String(found.version)) {
    return (
      <section className="directions minimized" aria-label="Directions">
        <span>
          <strong>Directions the review could take</strong>{" "}
          <span className="hint">
            {count} {count === 1 ? "direction" : "directions"}, hidden
          </span>
        </span>
        <button type="button" className="secondary small" onClick={() => hide(null)}>
          Show
        </button>
      </section>
    );
  }

  return (
    <section className="directions" aria-label="Directions">
      {folded ? (
        <details className="source">
          <summary>Directions explored (v{found.version})</summary>
          {cards}
        </details>
      ) : (
        <>
          <div className="directions-head">
            <h2>Directions the review could take</h2>
            <span className="directions-actions">
              <button type="button" className="secondary small" disabled={busy || job !== null} onClick={() => void explore()}>
                Explore again
              </button>
              <button type="button" className="secondary small" onClick={() => hide(String(found.version))}>
                Hide
              </button>
            </span>
          </div>
          {found.request && <p className="hint">You asked: “{found.request}”</p>}
          {found.notes && <p className="doc-note">{found.notes}</p>}
          <p className="hint">
            Pick one to draft its protocol, or tell the chat how to change them and press Explore.
            {found.directions.some((d) => d.pilot?.total != null) &&
              " The counts are rough: they compare directions, they do not size a review."}
          </p>
          {cards}
        </>
      )}
      {viewing && <PaperViewer slug={slug} paper={viewing} inLibrary={false} onClose={() => setViewing(null)} />}
    </section>
  );
}

function hiddenKey(slug: string): string {
  return `literate:directions-hidden:${slug}`;
}

/** The directions version the person minimized in this project, if any. */
function readHidden(slug: string): string | null {
  try {
    return localStorage.getItem(hiddenKey(slug));
  } catch {
    return null;
  }
}

/** Why a direction has no pilot; with searching switched off (H2-16) there is nothing to say: "". */
export function pilotNote(reason: string | null): string {
  if (reason?.startsWith("searching is switched off")) return "";
  return `Quick search not run: ${reason ?? "no pilot"}`;
}
