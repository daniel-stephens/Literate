// Try the scoping draft's criteria on the person's own papers before approving it (SPEC §7 H7-2).
// The filter agent screens up to 10 library papers against the draft as a trial: no decision is
// recorded and the review does not move. The papers the criteria would exclude or leave unsure come
// first, so a criterion that works against the review shows up before it is adopted.
import { useContext, useEffect, useState } from "react";
import { Refused, useRunWait } from "../../access";
import { api, type TrialRow, type TrialView } from "../../api";
import { Working } from "../../PaperUpload";
import type { ItemData } from "./protocolEdits";
import { useJob } from "../../useJob";

const MAX_PAPERS = 10; // the server's default (stages/criteria_trial.py)

interface Props {
  slug: string;
  /** Papers in the library. */
  papers: number;
  /** The draft's version and criteria (inclusion then exclusion). */
  version: number;
  criteria: ItemData[];
  revision: number;
}

const LABEL: Record<string, string> = { include: "Include", exclude: "Exclude", unsure: "Unsure" };
const ORDER: Record<string, number> = { exclude: 0, unsure: 1, none: 2, include: 3 };

export default function CriteriaTrial({ slug, papers, version, criteria, revision }: Props) {
  const [view, setView] = useState<TrialView | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null); // the last trial could not be read
  const [loaded, setLoaded] = useState(0);
  const held = useRunWait(); // a running job, else no model connection (#995)
  const refused = useContext(Refused);

  useEffect(() => {
    let live = true;
    api
      .criteriaTrial(slug)
      .then((latest) => {
        if (!live) return;
        setView(latest);
        setLoadError(null);
      })
      .catch((err: Error) => {
        if (live) setLoadError(err.message);
      });
    return () => {
      live = false;
    };
  }, [slug, revision, version, loaded]);

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setError(message);
    setLoaded((n) => n + 1);
  });

  async function start() {
    setError(null);
    try {
      setJobId((await api.tryCriteria(slug)).job_id);
    } catch (err) {
      setError((err as Error).message);
      refused(err);
    }
  }

  // an older draft's criteria may have changed: then only the ids are shown, not today's texts
  const texts = view === null || view.current ? new Map(criteria.map((c) => [c.id, c.text])) : null;
  const trial = view?.trial ?? null;
  const rows = trial ? [...trial.rows].sort((a, b) => ORDER[a.decision ?? "none"] - ORDER[b.decision ?? "none"]) : [];
  const flagged = rows.filter((r) => r.decision === "exclude" || r.decision === "unsure").length;
  const unjudged = rows.filter((r) => r.decision === null).length;
  const tried = Math.min(papers, MAX_PAPERS);

  return (
    <section className="criteria-trial" aria-label="Try the criteria on your papers">
      <h2>Try the criteria on your papers</h2>
      <p className="quiet">
        Before you approve, the filter agent screens {papers > MAX_PAPERS ? `${MAX_PAPERS} of your papers` : "your papers"}{" "}
        against these criteria. Nothing is recorded as a decision. A paper you uploaded because it belongs in the review
        but that the criteria would exclude points to a criterion to change.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {loadError && <p className="hint">The last trial could not be read: {loadError}</p>}
      {papers === 0 ? (
        <p className="hint">Upload your papers under Sources to try the criteria on them.</p>
      ) : jobId !== null ? (
        <Working text={`The filter agent is screening ${tried === 1 ? "your paper" : `${tried} papers`}…`} />
      ) : (
        <p>
          <button type="button" disabled={held !== null} title={held ?? undefined} onClick={() => void start()}>
            {trial ? "Try again" : `Try the criteria on ${tried === 1 ? "1 paper" : `${tried} papers`}`}
          </button>
        </p>
      )}
      {trial && jobId === null && (
        <>
          {!view?.current && (
            <p className="notice" role="status">
              These results tried protocol v{trial.protocol_version}; the draft is now v{version}. Try again to see
              the current criteria.
            </p>
          )}
          <p className="trial-summary">
            {summary(rows.length, flagged, unjudged)}
            {trial.stopped === "budget" ? " The budget ran out before every paper was tried." : ""}
          </p>
          <ul className="trial-rows">
            {rows.map((row) => (
              <TrialItem key={row.paper_id} row={row} texts={texts} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function TrialItem({ row, texts }: { row: TrialRow; texts: Map<string, string> | null }) {
  const ids = row.criterion ? row.criterion.split(",").map((id) => id.trim()).filter(Boolean) : [];
  return (
    <li className={row.decision ?? "none"}>
      <div className="verdict-line">
        <span className={`verdict ${row.decision ?? "none"}`}>{row.decision ? LABEL[row.decision] : "Not judged"}</span>
        <strong>{row.title}</strong>
      </div>
      {ids.length > 0 && (
        <ul className="trial-criteria" aria-label="Criteria">
          {ids.map((id) => (
            <li key={id}>
              <span className="criterion-id">{id}</span>
              {texts !== null && ` ${texts.get(id) ?? "not in this draft"}`}
            </li>
          ))}
        </ul>
      )}
      <p className="quiet">{row.reason}</p>
    </li>
  );
}

/** One line on the trial: how many papers the criteria would exclude or leave unsure, and how many were not judged. */
export function summary(total: number, flagged: number, unjudged: number): string {
  if (flagged === 0 && unjudged === 0) {
    return total === 1 ? "The paper would be included." : `All ${total} papers would be included.`;
  }
  const count = (n: number) => (total === 1 ? "The paper" : `${n} of ${total} papers`);
  const parts: string[] = [];
  if (flagged > 0) parts.push(`${count(flagged)} would be excluded or left unsure`);
  if (unjudged > 0) {
    const who = flagged > 0 ? String(unjudged) : count(unjudged);
    parts.push(`${who} could not be judged`);
  }
  const it = flagged + unjudged === 1 ? "it" : "these";
  return `${parts.join(", and ")}. Check ${it} before you approve.`;
}
