// The Full text step of the Filter page (H8-3, PRISMA 2020 flow diagram and item 16): every
// report kept at title and abstract is sought, then read in full. A report that cannot be had is
// marked not retrieved with a reason, which is not an exclusion; an exclusion names exactly one
// reason, a protocol criterion or "other" in words; reports of one study are linked under a
// primary report and count once. The paper table is the title/abstract one (FilterPage `Queue`).
// `FilterSteps` puts the two steps side by side when the review type has both.
import { useCanAct, useRunWait } from "../../access";
import { useMemo, useState } from "react";
import { api, type Paper, type ProjectStatus } from "../../api";
import { useLoad } from "../../data/useLoad";
import { Disagreements, dualBlockers, dualPhase, useDual } from "./DualScreening";
import FilterPage, { Queue } from "./FilterPage";
import { DECISION_WORDS, filterFacts } from "./filterView";
import FulltextReport from "./FulltextReport";
import {
  FULLTEXT_CHIPS,
  OTHER,
  countLines,
  fulltextBlockers,
  fulltextMatches,
  fulltextRows,
  rowVersion,
  type FulltextChip,
  type FulltextRow,
} from "./fulltextView";
import PaperViewer from "../../PaperViewer";
import { Working } from "../../PaperUpload";
import { Retrieval, StudyLink } from "./ReportRecords";
import { FILTER_STEPS } from "../../stages";
import { CostEstimate } from "../../CostEstimate";
import { useJob } from "../../useJob";
import { Blockers } from "../../Workbench";

const FULLTEXT = "filter.fulltext";

interface Props {
  slug: string;
  person: string;
  status: ProjectStatus;
  /** Bumped by the stage view whenever something changed on the server. */
  revision: number;
  onChanged: () => void;
  /** The API's message when approving a screening step was refused (H8-4). */
  refusal?: { checkpoint: string; message: string } | null;
}

/** The Filter page: one step for a scoping review, "Title & abstract" and "Full text" otherwise. */
export function FilterSteps(props: Props) {
  const { status } = props;
  const checkpoints = status.checkpoints ?? [];
  const [chosen, setChosen] = useState<string | null>(null);
  if (!checkpoints.includes(FULLTEXT)) return <FilterPage {...props} />;
  const step = chosen ?? (status.checkpoint === FULLTEXT ? FULLTEXT : "filter");
  const at = checkpoints.indexOf(status.checkpoint);
  const reached = status.done || status.checkpoint === "done" || (at >= 0 && at >= checkpoints.indexOf(FULLTEXT));
  return (
    <>
      <nav className="viewer-tabs filter-steps" role="tablist" aria-label="Screening steps">
        {Object.entries(FILTER_STEPS).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={step === id}
            className={step === id ? "chosen" : undefined}
            onClick={() => setChosen(id)}
          >
            {label}
          </button>
        ))}
      </nav>
      <div role="tabpanel" aria-label={FILTER_STEPS[step]}>
        {step === "filter" ? (
          <FilterPage {...props} />
        ) : reached ? (
          <FulltextPage {...props} />
        ) : (
          <p className="quiet">
            Full text comes after you approve the title and abstract screening. Every paper included there, or left
            unsure, is then read in full.
          </p>
        )}
      </div>
    </>
  );
}

export default function FulltextPage({ slug, person, status, revision, onChanged, refusal = null }: Props) {
  // what an action or a finished run said went wrong; a failed load is `loaded.error`
  const [failed, setFailed] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [chip, setChip] = useState<FulltextChip | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [viewing, setViewing] = useState<Paper | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const current = status.checkpoint === FULLTEXT;
  const editable = current && status.status !== "approved";
  const named = useCanAct(person);
  const runWait = useRunWait(); // no model connection (#995): a run would be refused
  const by = person.trim();
  const [dual, dualError] = useDual(slug, revision + reload);
  const phase = dualPhase(dual, FULLTEXT);

  // the reports, the library and the criteria's words, read together (H14-2a's loader): a reload
  // keeps what is on screen until the new answer arrives, and a failed one keeps it and says why
  const loaded = useLoad(
    `fulltext:${slug}`,
    async () => {
      // the criteria are only words for the reasons: without the filter draft an id stands alone
      const [state, library, draft] = await Promise.all([
        api.fulltext(slug),
        api.papers(slug),
        api.draft(slug, "filter").catch(() => null),
      ]);
      return {
        state,
        papers: Array.isArray(library?.papers) ? library.papers : [],
        criteria: filterFacts(draft).criteria,
      };
    },
    { revision: revision + reload },
  );
  const state = loaded.data?.state ?? null;
  const papers = loaded.data?.papers ?? null;
  const criteria = useMemo(() => loaded.data?.criteria ?? [], [loaded.data]);
  const error = failed ?? loaded.error;

  useJob(slug, jobId, (message) => {
    setJobId(null);
    setFailed(message);
    setReload((n) => n + 1);
    onChanged();
  });

  const rows = useMemo(() => (state && papers ? fulltextRows(state.reports, papers) : []), [state, papers]);
  const shownChip: FulltextChip = chip ?? (rows.some((r) => r.needsYou) ? "needs" : "all");
  const shown = rows.filter((r) => fulltextMatches(r, shownChip));
  const row = rows.find((r) => r.paper.id === selected) ?? shown[0] ?? null;

  async function act(work: () => Promise<unknown>, message: string) {
    setBusy(true);
    setFailed(null);
    try {
      await work();
      setNotice(message);
      setReload((n) => n + 1);
      onChanged();
    } catch (err) {
      setFailed((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (state === null || papers === null) {
    return error ? (
      <p className="error" role="alert">
        {error}
      </p>
    ) : (
      <p className="quiet">Loading the full-text screening…</p>
    );
  }

  const text = (id: string) => criteria.find((c) => c.id === id)?.text ?? null;
  const reasonWords = (id: string) => (id === OTHER ? "other reason" : [id, text(id)].filter(Boolean).join(" "));
  const decided = state.reports.filter((r) => r.agent !== null || r.hidden).length;
  const withheld = new Set(state.reports.filter((r) => r.hidden).map((r) => r.paper));
  return (
    <div className="screen-page">
      <section className="screen-progress" aria-label="Full-text counts">
        <dl className="fulltext-counts">
          {countLines(state.counts, reasonWords).map((line) => (
            <div key={line.label}>
              <dt>{line.label}</dt>
              <dd>{line.value}</dd>
            </div>
          ))}
        </dl>
      </section>
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {current &&
        (jobId !== null ? (
          <Working text="The agent is reading the full text of each report…" />
        ) : status.status === "awaiting_review" ? (
          <Blockers
            // every report without a blind decision is either listed by fulltextBlockers as
            // needing one, or settled by its study's link, which the server does not wait for
            blockers={[...fulltextBlockers(rows), ...dualBlockers(phase, () => true, dualError)]}
            ready="Every report is decided by you or marked not retrieved." />
        ) : status.status !== "approved" ? (
          <section className="screen-controls" aria-label="Full-text screening">
            <p>
              The agent reads each retrieved report in full and gives one reason for every exclusion. A report with no
              PDF waits: upload it on the Gather page, or mark it not retrieved.{" "}
              {dual?.dual
                ? "You decide every report yourself, blind: the agent's verdict shows once you have."
                : "You then confirm or change every decision."}
            </p>
            <div className="actions">
              <button
                type="button"
                disabled={!named || busy || runWait !== null}
                title={runWait ?? undefined}
                onClick={() => {
                  setFailed(null);
                  api
                    .runFulltext(slug)
                    .then((job) => setJobId(job.job_id))
                    .catch((err: Error) => setFailed(err.message));
                }}
              >
                {decided > 0 ? "Resume the full-text agent" : "Run the full-text agent"}
              </button>
            </div>
          </section>
        ) : null)}
      {current && status.status !== "approved" && status.status !== "awaiting_review" && (
        <CostEstimate slug={slug} run="filter.fulltext" running={jobId !== null || status.status === "drafting"} />
      )}
      {dualError && (
        <p className="error" role="alert">
          {dualError}
        </p>
      )}
      {phase && (
        <Disagreements
          slug={slug}
          person={person}
          phase={phase}
          titles={new Map(papers.map((p) => [p.id, p.title]))}
          criteria={criteria}
          editable={editable}
          refusal={refusal?.checkpoint === FULLTEXT ? refusal.message : null}
          waitsFor={(paper) => !rows.some((r) => r.paper.id === paper && r.settledByLink)}
          onOpen={(id) => {
            setChip("all");
            setSelected(id);
          }}
          onChanged={() => {
            setReload((n) => n + 1);
            onChanged();
          }}
        />
      )}
      {rows.length === 0 ? (
        <p className="quiet">No report is sought: no paper was included, or left unsure, at title and abstract.</p>
      ) : (
        <div className="screen-layout">
          <Queue<FulltextChip, FulltextRow>
            rows={rows}
            shown={shown}
            chip={shownChip}
            selected={row?.paper.id ?? null}
            onChip={setChip}
            onSelect={setSelected}
            chips={FULLTEXT_CHIPS}
            match={fulltextMatches}
            flags={(r) => (
              <>
                {r.retrieval === "waiting" && <span className="chip warn">No PDF</span>}
                {r.retrieval === "not_retrieved" && <span className="chip">Not retrieved</span>}
                {r.linked.length > 0 && <span className="chip">{r.primary ? "Primary report" : "Linked report"}</span>}
                {withheld.has(r.paper.id) && <span className="verdict hidden">Agent: hidden</span>}
              </>
            )}
            keys="Choose a report to read its full text and decide."
          />
          {row && (
            <FulltextReport
              key={rowVersion(row)}
              row={row}
              criteria={criteria}
              reasonWords={reasonWords}
              editable={editable}
              named={named}
              busy={busy}
              blindAll={dual?.dual === true}
              withheld={withheld.has(row.paper.id)}
              onOpen={() => setViewing(row.paper)}
              onDecide={(decision, criterion, reason) =>
                void act(
                  () => api.decideFulltext(slug, by, { paper: row.paper.id, decision, criterion, reason }),
                  `Recorded: ${DECISION_WORDS[decision].toLowerCase()}.`,
                )
              }
              onAgree={() =>
                void act(() => api.confirmFulltext(slug, by, [row.paper.id]), "Recorded: you agree with the agent.")
              }
            >
              <Retrieval
                row={row}
                editable={editable}
                named={named}
                busy={busy}
                onSave={(value, reason) =>
                  void act(
                    () => api.markRetrieval(slug, by, row.paper.id, value, reason),
                    value === "not_retrieved" ? "Marked not retrieved." : "Marked retrieved.",
                  )
                }
              />
              <StudyLink
                row={row}
                rows={rows}
                editable={editable}
                named={named}
                busy={busy}
                onLink={(reports, primary) => {
                  // an unticked report is taken out first: the server refuses a link that would
                  // separate linked reports without being asked (#772)
                  const out = row.linked.filter((id) => !reports.includes(id));
                  const linked = reports.length > 1;
                  // this report leaves its study for another: it alone is taken out, and the
                  // reports it leaves stay linked to each other (#795)
                  const leaving = linked && out.length > 0 && !row.linked.some((id) => reports.includes(id));
                  const unlink = out.length === 0 ? [] : !linked || leaving ? [row.paper.id] : out;
                  void act(
                    async () => {
                      if (unlink.length > 0) await api.unlinkStudy(slug, by, unlink);
                      try {
                        if (linked) await api.linkStudy(slug, by, reports, primary);
                      } catch (err) {
                        if (unlink.length > 0) {
                          // the unlink stands: read the studies again, so the form shows them as
                          // they are now and a retry does not unlink the same reports again
                          setReload((n) => n + 1);
                          onChanged();
                        }
                        throw err;
                      }
                    },
                    [
                      unlink.length > 0 && (unlink[0] === row.paper.id ? "Took this report out of its study." : `Took ${unlink.length} out of the study.`),
                      linked && `Linked ${reports.length} reports as one study.`,
                    ]
                      .filter(Boolean)
                      .join(" "),
                  );
                }}
              />
            </FulltextReport>
          )}
        </div>
      )}
      {viewing && (
        <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} person={person} />
      )}
    </div>
  );
}
