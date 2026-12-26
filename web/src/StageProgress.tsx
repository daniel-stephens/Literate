// The progress bar at the top of a stage page (H13-3): how many papers are done and how many
// are left at the stage's checkpoint, as the server counts them from the log
// (`GET /projects/{slug}/progress/{checkpoint}`). A stage with no per-paper work has no bar.
import { useEffect, useState } from "react";
import { api, type StageProgressFact } from "./api";
import { stageOf } from "./stages";
import { useLoadOrder } from "./data/useLoadOrder";

/** The checkpoint whose progress the page of `stage` shows: the review's current checkpoint when
 * it is in that stage (Gather's steps and Filter's two steps each show their own), else the
 * stage's last checkpoint the review uses. `null` when the stage has no checkpoint here. */
export function progressCheckpoint(
  stage: string,
  current: string,
  checkpoints: readonly string[] | undefined,
): string | null {
  if (stage === "done") return null; // a finished review: the server has no such checkpoint to count
  if (stageOf(current) === stage) return current;
  const used = (checkpoints ?? [stage]).filter((checkpoint) => stageOf(checkpoint) === stage);
  return used.length > 0 ? used[used.length - 1] : null;
}

/** "12 of 40 papers screened · 28 left", "All 40 papers screened", or "1 of 1 paper read" (a lone
 * paper reads as a count too, not "The paper is read"). */
export function progressLine(progress: StageProgressFact): string {
  const { done, total, what } = progress;
  const unit = total === 1 ? progress.unit.replace(/s$/, "").replace(/ie$/, "y") : progress.unit;
  if (done >= total) return total === 1 ? `1 of 1 ${unit} ${what}` : `All ${total} ${unit} ${what}`;
  return `${done} of ${total} ${unit} ${what} · ${total - done} left`;
}

interface Props {
  slug: string;
  /** The stage the page shows. */
  stage: string;
  /** The review's current checkpoint, and the checkpoints its type uses. */
  checkpoint: string;
  checkpoints?: readonly string[];
  /** Changes when the project recorded something (the stage view's event counter): read again. */
  revision: number;
}

export default function StageProgress({ slug, stage, checkpoint, checkpoints, revision }: Props) {
  const asked = progressCheckpoint(stage, checkpoint, checkpoints);
  const [found, setFound] = useState<StageProgressFact | null>(null);
  const loads = useLoadOrder();

  useEffect(() => {
    // a newer read does not drop this one, so a run's events cannot keep the bar old (#890)
    const { seq, take } = loads.start(`${slug}\n${asked}`);
    if (asked === null) return;
    api
      .progress(slug, asked)
      .then((answer) => {
        if (take()) setFound(answer?.progress ?? null);
      })
      // no bar is better than an error on every page: the pages say what they need themselves
      .catch(() => {
        if (seq === loads.started() && take()) setFound(null); // not while a later read may still answer
      });
  }, [slug, asked, revision, loads]);

  // the last answer is kept while the next is read, so the bar does not blink on every paper
  if (asked === null || found === null || found.checkpoint !== asked || found.total === 0) return null;
  const line = progressLine(found);
  return (
    <div className="stage-progress">
      <p className="stage-progress-line">{line}</p>
      <div
        className="stage-progress-bar"
        role="progressbar"
        aria-label={`${found.unit.charAt(0).toUpperCase()}${found.unit.slice(1)} ${found.what}`}
        aria-valuemin={0}
        aria-valuemax={found.total}
        aria-valuenow={Math.min(found.done, found.total)}
        aria-valuetext={line}
      >
        <span style={{ width: `${Math.min(100, (found.done / found.total) * 100)}%` }} />
      </div>
    </div>
  );
}
