// The gap analysis on the Gather page (SPEC §7 H13-2). A gap agent reads the protocol and the
// library's records, and nothing of the reviewers' own view, and names what the library lacks
// (core/gaps.py, stages/gaps.py). Each gap is a suggestion: a person accepts or dismisses it.
// Nothing here searches or changes the library.
import { useState } from "react";
import { api } from "../../api";
import { useLoad } from "../../data/useLoad";
import { useJob } from "../../useJob";
import { Working } from "../../PaperUpload";
import { useCanAct, useRunWait } from "../../access";

/** As ``GAP_KINDS`` of ``literate.core.gaps``. */
const KINDS: Record<string, string> = {
  topic: "A topic",
  method: "A method or study design",
  population: "A population or setting",
  period: "A period",
  source: "A kind of source",
  perspective: "A perspective",
  other: "Something else",
};
const MAX_NOTE = 1000; // core/gaps.py MAX_NOTE

interface Props {
  slug: string;
  person: string;
  /** Papers in the library now. */
  papers: number;
}

export default function GapAnalysis({ slug, person, papers }: Props) {
  // nothing gathered yet: nothing to load. Loaded again when the library grows, after a run and
  // after a decision, with the analysis on screen meanwhile
  const gaps = useLoad(papers === 0 ? null : `gaps:${slug}`, () => api.gaps(slug), { revision: papers });
  const view = gaps.data;
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [failed, setFailed] = useState<string | null>(null); // a run or a decision that failed
  const error = failed ?? gaps.error;
  const [notes, setNotes] = useState<Record<string, string>>({});
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setFailed(message);
    gaps.reload();
  });

  if (papers === 0) return null; // nothing gathered yet: nothing to read

  function run() {
    setFailed(null);
    setStarting(true); // one click, one run: each run spends budget and writes a version
    api
      .runGaps(slug)
      .then((job) => setJobId(job.job_id))
      .catch((err: Error) => setFailed(err.message))
      .finally(() => setStarting(false));
  }

  async function decide(version: number, gap: string, decision: "accepted" | "dismissed") {
    setBusy(true);
    setFailed(null);
    try {
      await api.decideGap(slug, person.trim(), version, gap, decision, (notes[gap] ?? "").trim() || null);
      setNotes((all) => ({ ...all, [gap]: "" }));
      gaps.reload();
    } catch (err) {
      setFailed((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const analysis = view?.analysis ?? null;
  const now = view?.library_now ?? papers;
  return (
    <section className="blind-check gap-analysis" aria-label="Gap analysis">
      <h2>Gap analysis</h2>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {view?.error && (
        <p className="error" role="alert">
          The latest gap analysis cannot be read: {view.error}
        </p>
      )}
      {jobId !== null ? (
        <Working text="The gap agent is reading the protocol and the library… The run goes on if you leave this page; its result is here when you come back." />
      ) : analysis === null ? (
        <>
          <p className="quiet">
            An independent reading of what this library lacks. The gap agent reads the protocol and each paper's
            title, year, venue and abstract. It is not shown your brief, your chat, your notes or your decisions, so its
            reading does not lean on yours. It suggests; you accept or dismiss each gap. This is optional.
          </p>
          <button type="button" disabled={!named || starting || runWait !== null} title={runWait ?? undefined} onClick={run}>
            Run the gap analysis
          </button>
        </>
      ) : (
        <>
          <p className="quiet">
            The gap agent read the protocol and {analysis.library_size === 1 ? "1 paper" : `${analysis.library_size} papers`}
            , without your own view of the library. Accepting a gap records that you agree the library lacks it; it
            searches for nothing.
          </p>
          {now !== analysis.library_size && (
            <p className="notice" role="status">
              The library now has {now === 1 ? "1 paper" : `${now} papers`}: this analysis read {analysis.library_size}. Run
              it again to read the library as it is.
            </p>
          )}
          {analysis.gaps.length === 0 ? (
            <p>The agent named no gap: it found the library covers the protocol.</p>
          ) : (
            <ul className="gaps">
              {analysis.gaps.map((gap) => (
                <li key={gap.id} aria-label={`Gap ${gap.id}`}>
                  <p>
                    <span className="perspective-kind">{KINDS[gap.kind] ?? KINDS.other}</span> <strong>{gap.missing}</strong>
                  </p>
                  <p>{gap.why}</p>
                  <p className="hint">In the library: {gap.evidence}</p>
                  {gap.terms.length > 0 && <p className="hint">Terms: {gap.terms.join(" · ")}</p>}
                  {gap.decision && (
                    <p className="gap-decision">
                      <span className={`pill ${gap.decision.decision === "accepted" ? "approved" : ""}`}>
                        {gap.decision.decision === "accepted" ? "Accepted" : "Dismissed"}
                      </span>{" "}
                      by {gap.decision.by}
                      {gap.decision.note ? `: ${gap.decision.note}` : ""}
                    </p>
                  )}
                  <div className="gap-actions">
                    <input
                      aria-label={`Note on ${gap.id}`}
                      placeholder="A note (optional)"
                      maxLength={MAX_NOTE}
                      value={notes[gap.id] ?? ""}
                      onChange={(e) => setNotes({ ...notes, [gap.id]: e.target.value })}
                    />
                    <button
                      type="button"
                      className="secondary small"
                      disabled={!named || busy || gap.decision?.decision === "accepted"}
                      aria-label={`Accept ${gap.id}`}
                      onClick={() => void decide(analysis.version, gap.id, "accepted")}
                    >
                      Accept
                    </button>
                    <button
                      type="button"
                      className="secondary small"
                      disabled={!named || busy || gap.decision?.decision === "dismissed"}
                      aria-label={`Dismiss ${gap.id}`}
                      onClick={() => void decide(analysis.version, gap.id, "dismissed")}
                    >
                      Dismiss
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {analysis.notes && <p className="doc-note">{analysis.notes}</p>}
          <button type="button" className="secondary" disabled={!named || starting || runWait !== null} title={runWait ?? undefined} onClick={run}>
            Run again
          </button>
        </>
      )}
    </section>
  );
}
