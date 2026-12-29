// Directions a review could take (H1-6), for someone who does not yet know what they want. Each
// card shows a review question, what it would find, who it helps and how wide it is, with a pilot
// search: a rough paper count and example papers (open one in the viewer). "Draft this" starts the
// scoping draft from that direction; nothing is drafted until the person picks one.
import { useContext, useEffect, useState } from "react";
import { api, type Directions, type Paper } from "../../api";
import PaperViewer from "../../PaperViewer";
import { useJob } from "../../useJob";
import { connectorLabel } from "../../reviewConfig";
import { Refused, useCanAct, useRunWait, READ_ONLY } from "../../access";

interface Props {
  slug: string;
  person: string;
  /** Reloads when anything is recorded in the project. */
  revision: number;
  /** Whether a draft can start now (scoping is not awaiting review or approved). */
  canDraft: boolean;
  /** Fold the cards away, for when a draft is already on the page. */
  folded: boolean;
  /** Said in place of nothing when it is folded and no directions were explored: under its own
   * tab an empty panel would look broken (H14-1d). */
  none?: string;
  onStarted: (message: string) => void;
  /** A draft was started from a direction: the page shows where the draft will be (H14-1d). */
  onDrafting?: () => void;
  /** A run could not be started. */
  onError: (message: string) => void;
  /** The run `jobId` failed: said only here, so it stays until the person does something else. */
  onFailed: (message: string, jobId: string) => void;
}

const SCOPE_LABEL = { narrow: "Narrow", medium: "Medium", broad: "Broad" } as const;

export default function DirectionCards({ slug, person, revision, canDraft, folded, none, onStarted, onDrafting, onError, onFailed }: Props) {
  const [found, setFound] = useState<Directions | null>(null);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<Paper | null>(null);
  const [job, setJob] = useState<{ id: string; what: string } | null>(null);
  const named = useCanAct(person);
  const held = useRunWait(); // a running job, else no model connection (#995): both hold a run
  const refused = useContext(Refused);

  // a failed explore leaves the stage as it was, so only the job says why: report it
  useJob(slug, job?.id ?? null, (message) => {
    if (message && job) onFailed(`${job.what} failed: ${message.replace(/^The run stopped: /, "")}`, job.id);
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
      refused(err);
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
      onDrafting?.();
    } catch (err) {
      onError((err as Error).message);
      refused(err);
    } finally {
      setBusy(false);
    }
  }

  if (found === null) return null;
  if (found.version === null) {
    if (folded) return none ? <p className="quiet">{none}</p> : null;
    return (
      <section className="explore-invite">
        <div>
          <h2>Not sure what to review yet?</h2>
          <p className="hint">
            The agent can suggest a few directions, each with a quick search showing how much has been
            published. Say what interests you in the chat and press <strong>Explore</strong>, or start from
            the project brief alone.
          </p>
        </div>
        <button type="button" className="secondary" disabled={busy || job !== null || held !== null} title={held ?? undefined} onClick={() => void explore()}>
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
              <p className="hint">{pilotNote(d.pilot?.reason ?? null)}</p>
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
            disabled={!canDraft || !named || busy || job !== null || held !== null}
            title={!canDraft ? "Send the current draft back first" : !named ? READ_ONLY : (held ?? undefined)}
            onClick={() => void draft(d.id, d.title)}
          >
            Draft this
          </button>
        </li>
      ))}
    </ul>
  );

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
            <button type="button" className="secondary small" disabled={busy || job !== null || held !== null} title={held ?? undefined} onClick={() => void explore()}>
              Explore again
            </button>
          </div>
          {found.request && <p className="hint">You asked: “{found.request}”</p>}
          {found.notes && <p className="doc-note">{found.notes}</p>}
          <p className="hint">
            Pick one to draft its protocol, or tell the chat how to change them and press Explore. The counts
            are rough: they compare directions, they do not size a review.
          </p>
          {cards}
        </>
      )}
      {viewing && <PaperViewer slug={slug} paper={viewing} inLibrary={false} onClose={() => setViewing(null)} />}
    </section>
  );
}

/** Why a direction has no pilot; searching switched off (H2-16) reads as one short line. */
export function pilotNote(reason: string | null): string {
  if (reason?.startsWith("searching is switched off")) return "Quick search off: papers are added by upload";
  return `Quick search not run: ${reason ?? "no pilot"}`;
}
