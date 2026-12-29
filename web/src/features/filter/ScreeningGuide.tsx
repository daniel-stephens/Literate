// The person's screening guide on the Filter page (SPEC §7 H3-4c): their general notes, the guide in
// force rule by rule with the papers each rule came from, and a newer draft to adopt. The guide
// agent drafts from the person's decisions, notes and Filter chat; only the person adopts (rule 1).
import { useEffect, useState } from "react";
import { api, type Guide, type GuideRule, type ScreeningNote } from "../../api";
import { MAX_NOTE, type Criterion } from "./filterView";
import { Working } from "../../PaperUpload";
import { useJob } from "../../useJob";
import { useCanAct, useRunWait, cannot } from "../../access";

interface Props {
  slug: string;
  person: string;
  /** Titles of the library's papers, by id. */
  titles: Map<string, string>;
  criteria: Criterion[];
  /** Papers a person has decided: the guide is learned from them. */
  decided: number;
  /** Changes when the screening was reloaded. */
  revision: number;
  /** A re-screen changed the agent's decisions: reload the screening. */
  onChanged?: () => void;
  /** The filter checkpoint's status: no re-screen once approved; awaiting review is reopened. */
  stageStatus?: string;
}

type Overturns = { since_guide: number; batch: number; stale: number };

type Version = Guide & { version: number };

export default function ScreeningGuide({
  slug,
  person,
  titles,
  criteria,
  decided,
  revision,
  onChanged,
  stageStatus,
}: Props) {
  const [adopted, setAdopted] = useState<Version | null>(null);
  const [newest, setNewest] = useState<Version | null>(null);
  const [notes, setNotes] = useState<ScreeningNote[]>([]);
  const [draft, setDraft] = useState("");
  const [request, setRequest] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(0);
  const [overturns, setOverturns] = useState<Overturns | null>(null);
  const [rescreenJob, setRescreenJob] = useState<string | null>(null);
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  // the project is busy (a re-screen or a guide draft running): other actions would conflict
  const working = busy || rescreenJob !== null || jobId !== null;

  useEffect(() => {
    let live = true;
    Promise.all([api.screeningGuide(slug), api.screeningNotes(slug), api.overturns(slug).catch(() => null)])
      .then(async ([guide, written, overturned]) => {
        const last = guide.versions.length > 0 ? guide.versions[guide.versions.length - 1] : null;
        const later = last !== null && last !== guide.adopted?.version ? await api.guideVersion(slug, last) : null;
        if (!live) return;
        setAdopted(guide.adopted);
        setNewest(later);
        setNotes(written.notes);
        setOverturns(overturned);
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
  });

  useJob(slug, rescreenJob, (message) => {
    setRescreenJob(null);
    setError(message);
    setLoaded((n) => n + 1);
    onChanged?.();
  });

  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await work();
      setLoaded((n) => n + 1);
      return true;
    } catch (err) {
      setError((err as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  const criterionText = new Map(criteria.map((c) => [c.id, c.text]));

  return (
    <section className="screening-guide" aria-label="Your screening guide">
      <h2>Your screening guide</h2>
      <p className="quiet">
        The patterns in how you apply the criteria, written as rules the filter agent reads. The guide agent drafts it
        from your decisions, your notes and what you say in the chat; it is used only once you adopt it.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      <div className="guide-block">
        <h3>{adopted ? `Guide in force: v${adopted.version}` : "No guide yet"}</h3>
        {adopted ? (
          <Rules rules={adopted.rules} titles={titles} criterionText={criterionText} />
        ) : (
          <p className="hint">The filter agent screens on the criteria alone.</p>
        )}
      </div>

      {newest && (
        <div className="guide-block guide-new" role="group" aria-label={`Guide v${newest.version}, not adopted`}>
          <h3>
            New draft: v{newest.version} <span className="hint">by {newest.by}, not adopted</span>
          </h3>
          <Rules rules={newest.rules} titles={titles} criterionText={criterionText} />
          <button
            type="button"
            disabled={!named || working}
            onClick={() => void act(() => api.adoptGuide(slug, person.trim(), newest.version))}
          >
            Adopt this guide
          </button>
          {!named && <p className="hint">{cannot("adopt it")}</p>}
        </div>
      )}

      {overturns && overturns.since_guide > 0 && (
        <p className={overturns.since_guide >= overturns.batch ? "notice" : "hint"} role="status">
          You overturned the agent on {overturns.since_guide} {overturns.since_guide === 1 ? "paper" : "papers"}{" "}
          {adopted || newest ? "since the latest guide" : "so far"}.
          {overturns.since_guide >= overturns.batch
            ? " Draft a new guide below: the guide agent learns from what you changed."
            : ""}
        </p>
      )}

      {adopted && overturns && overturns.stale > 0 && stageStatus !== "approved" && (
        <div className="guide-block">
          {rescreenJob !== null ? (
            <Working
              text={`The filter agent is screening ${overturns.stale === 1 ? "1 paper" : `${overturns.stale} papers`} again with guide v${adopted.version}…`}
            />
          ) : (
            <p>
              <button
                type="button"
                className="secondary"
                disabled={!named || working || runWait !== null}
                title={runWait ?? undefined}
                onClick={() => {
                  setError(null);
                  api
                    .rescreen(slug, person.trim())
                    .then((job) => setRescreenJob(job.job_id))
                    .catch((err: Error) => setError(err.message));
                }}
              >
                Re-screen with guide v{adopted.version} ({overturns.stale} {overturns.stale === 1 ? "paper" : "papers"})
              </button>{" "}
              <span className="hint">
                The agent decided these alone under an older guide. Papers you decided are never screened again.
                {stageStatus === "awaiting_review" ? " This reopens the screening you submitted for review." : ""}
              </span>
            </p>
          )}
        </div>
      )}

      <div className="guide-block">
        {jobId !== null ? (
          <Working text="The guide agent is reading your decisions and notes…" />
        ) : decided === 0 ? (
          <p className="hint">Decide a few papers first: the guide is learned from your decisions and reasons.</p>
        ) : (
          <div className="guide-draft">
            <input
              aria-label="Instructions for the guide agent"
              placeholder="Optional: what the guide agent should attend to"
              value={request}
              onChange={(e) => setRequest(e.target.value)}
            />
            <button
              type="button"
              className="secondary"
              disabled={working || runWait !== null}
              title={runWait ?? undefined}
              onClick={() => {
                setError(null);
                api
                  .draftGuide(slug, request)
                  .then((job) => setJobId(job.job_id))
                  .catch((err: Error) => setError(err.message));
              }}
            >
              Draft a guide from my decisions ({decided})
            </button>
          </div>
        )}
      </div>

      <div className="guide-block">
        <h3>Your notes on the screening</h3>
        {notes.length === 0 ? (
          <p className="hint">Nothing yet. Write down a pattern you follow, or what you are unsure about.</p>
        ) : (
          <ul className="guide-notes">
            {notes.map((n, index) => (
              <li key={`${n.time}-${index}`}>
                {n.text}{" "}
                <span className="hint">
                  · {n.by}, <time dateTime={n.time}>{n.time.slice(0, 10)}</time>
                </span>
              </li>
            ))}
          </ul>
        )}
        <form
          className="guide-note-form"
          onSubmit={(event) => {
            event.preventDefault();
            const text = draft.trim();
            if (!text) return;
            void act(() => api.addScreeningNote(slug, person.trim(), text)).then((ok) => {
              if (ok) setDraft("");
            });
          }}
        >
          <textarea
            aria-label="A note on the screening"
            rows={2}
            maxLength={MAX_NOTE}
            value={draft}
            placeholder="For example: anything built from synthetic emails counts as email QA."
            onChange={(e) => setDraft(e.target.value)}
          />
          <button type="submit" className="secondary" disabled={!named || working || draft.trim() === ""}>
            Add note
          </button>
        </form>
      </div>
    </section>
  );
}

function Rules({
  rules,
  titles,
  criterionText,
}: {
  rules: GuideRule[];
  titles: Map<string, string>;
  criterionText: Map<string, string>;
}) {
  if (rules.length === 0) return <p className="hint">This version has no rules.</p>;
  return (
    <ol className="guide-rules">
      {rules.map((rule) => (
        <li key={rule.id}>
          <p>
            <span className="crit-id">{rule.criterion === "general" ? "General" : rule.criterion}</span>{" "}
            {rule.criterion !== "general" && criterionText.has(rule.criterion) && (
              <span className="hint">{criterionText.get(rule.criterion)}</span>
            )}
          </p>
          <p>{rule.text}</p>
          {rule.from_papers.length > 0 && (
            <p className="hint">
              From: {rule.from_papers.map((id) => titles.get(id) ?? id).join("; ")}
            </p>
          )}
        </li>
      ))}
    </ol>
  );
}
