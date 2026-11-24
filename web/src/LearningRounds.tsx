// The learning rounds on the Filter page (SPEC §7 H3-5c): the calibration papers chosen in rounds of
// 5, where the agent with the person's guide is least sure. The person labels what is chosen, starts
// the next round, and sees where the agent decided differently. The agent's verdicts on papers the
// person has not labelled are never shown (rule 5): the API does not return them.
import { useEffect, useState } from "react";
import { api, type RoundsView } from "./api";
import { Working } from "./PaperUpload";
import { useJob } from "./useJob";

interface Props {
  slug: string;
  /** Titles of the library's papers, by id. */
  titles: Map<string, string>;
  /** Changes when the screening was reloaded (a decision was saved). */
  revision: number;
  /** Open a paper in the screening queue. */
  onOpen: (paperId: string) => void;
  /** The round chose new papers: reload the screening so the queue shows them. */
  onChanged: () => void;
}

const WORD: Record<string, string> = { include: "include", exclude: "exclude", unsure: "unsure" };

export default function LearningRounds({ slug, titles, revision, onOpen, onChanged }: Props) {
  const [view, setView] = useState<RoundsView | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(0);

  useEffect(() => {
    let live = true;
    api
      .rounds(slug)
      .then((latest) => {
        if (live) setView(latest);
      })
      .catch((err: Error) => {
        if (live) setError(err.message);
      });
    return () => {
      live = false;
    };
  }, [slug, revision, loaded]);

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    setLoaded((n) => n + 1);
    onChanged();
  });

  if (view === null) return error ? <p className="error">{error}</p> : null;

  const title = (id: string) => titles.get(id) ?? id;
  const labelled = new Set(view.labelled);
  const toLabel = view.sample.filter((p) => !labelled.has(p));
  const classic = view.rounds.length === 0 && view.why_not?.includes("already labelled");

  return (
    <section className="learning-rounds" aria-label="Learning rounds">
      <h2>Learning rounds</h2>
      {classic ? (
        <p className="quiet">
          Rounds are not in use: the calibration papers were chosen up front and you have labelled them all.
        </p>
      ) : (
        <>
          <p className="quiet">
            Label papers in rounds of 5. After each round the filter agent, reading your guide, tries up to 40 unlabelled
            papers and picks the ones it is least sure of for you to label next, until {view.size} are labelled. You never
            see what it said about a paper before you label it.
          </p>
          <p className="rounds-progress">
            <strong>
              {view.sample.length} of {view.size}
            </strong>{" "}
            calibration papers chosen, {view.labelled.length} labelled
            {view.rounds.length > 0 ? ` · round ${view.rounds[view.rounds.length - 1].round}` : " · round 1"}
          </p>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {toLabel.length > 0 && (
            <div>
              <h3>Label these next</h3>
              <ul className="rounds-papers">
                {toLabel.map((id) => (
                  <li key={id}>
                    <button type="button" className="link" onClick={() => onOpen(id)}>
                      {title(id)}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {jobId !== null ? (
            <Working text="The filter agent is trying papers with your guide to choose the next round…" />
          ) : (
            <p>
              <button
                type="button"
                disabled={!view.can_start}
                onClick={() => {
                  setError(null);
                  api
                    .startRound(slug)
                    .then((job) => setJobId(job.job_id))
                    .catch((err: Error) => setError(err.message));
                }}
              >
                Start the next round
              </button>
              {!view.can_start && view.why_not && <span className="hint"> {view.why_not}</span>}
            </p>
          )}
          {view.waiting && <p className="hint">Screening waits: {view.waiting}.</p>}
          {view.disagreements.length > 0 && (
            <div>
              <h3>Where the agent decided differently</h3>
              <ul className="rounds-papers">
                {view.disagreements.map((d) => (
                  <li key={d.paper_id}>
                    <button type="button" className="link" onClick={() => onOpen(d.paper_id)}>
                      {title(d.paper_id)}
                    </button>{" "}
                    <span className="hint">
                      round {d.round}, {d.guide_version ? `guide v${d.guide_version}` : "no guide"}: the agent said{" "}
                      {d.agent ? WORD[d.agent] : "nothing it could judge"}, you decided {WORD[d.human]}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="hint">
                Draft a guide from your decisions below: the guide agent reads these and changes the rules so the guide
                would decide as you did.
              </p>
            </div>
          )}
        </>
      )}
    </section>
  );
}
