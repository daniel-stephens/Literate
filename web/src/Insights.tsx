// What happened to the papers (H5-9): the flow from the total to what is left, and charts of why,
// who, when and from where. Every number comes from GET /insights, computed from the log, and opens
// the papers behind it, so a person can defend it. This view only reads: it never moves a stage.
import { useEffect, useState } from "react";
import { api, type InsightBucket, type Insights as Data, type Paper } from "./api";
import PaperViewer from "./PaperViewer";

interface Props {
  slug: string;
  /** Bumped when the project changes, so the counts reload. */
  revision: number;
}

/** The number a person has opened; its papers are read from the latest counts, so they never go stale. */
interface Opened {
  section: string;
  key: string;
}

type Open = (section: string, key: string) => void;

/** The title and papers of an opened number, or null when the counts no longer have any. */
function lookup(data: Data, { section, key }: Opened): { title: string; ids: readonly string[] } | null {
  const of = (bucket: InsightBucket | undefined, title = bucket?.label) =>
    bucket && title && bucket.count > 0 ? { title, ids: bucket.paper_ids } : null;
  const find = (buckets: InsightBucket[]) => buckets.find((b) => b.key === key);
  if (section === "reasons" || (section === "flow" && key.startsWith("reason:"))) {
    // the flow's top reasons open their papers in the flow card
    const bucket = data.exclusion_reasons.find((b) => b.key === key.replace(/^reason:/, ""));
    return of(bucket, bucket && reasonLabel(bucket));
  }
  if (section === "flow") {
    if (key === "excluded") return of(excludedBucket(data));
    if (key === "library") return of(data.flow.library, "Papers screened"); // the words on its box
    return of(data.flow[key as keyof Data["flow"]]);
  }
  if (section === "deciders") return of(find(data.deciders));
  if (section === "sources") return of(find(data.sources));
  if (section === "quotes") return of(find(data.quote_checks));
  if (section === "years") {
    const [year, which] = key.split(":");
    const row = data.years.find((y) => y.year === year);
    return row ? of(which === "included" ? row.included : row.library, `${yearLabel(year)}, ${which === "included" ? "included" : "in the library"}`) : null;
  }
  return of(data.answers.find((q) => q.question_id === section)?.buckets.find((b) => b.key === key));
}

/** Every paper excluded in the end, by the agent or a person. */
function excludedBucket({ flow }: Data): InsightBucket {
  const kept = new Set(flow.after_person.paper_ids);
  const ids = flow.library.paper_ids.filter((id) => !kept.has(id));
  return { key: "excluded", label: "Excluded", count: ids.length, paper_ids: ids };
}

function yearLabel(year: string): string {
  return year === "unknown" ? "Year unknown" : year;
}

export default function Insights({ slug, revision }: Props) {
  const [data, setData] = useState<Data | null>(null);
  const [papers, setPapers] = useState<Map<string, Paper>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState<Opened | null>(null);
  const [viewing, setViewing] = useState<Paper | null>(null);

  useEffect(() => {
    let current = true;
    Promise.all([api.insights(slug), api.papers(slug)])
      .then(([counts, library]) => {
        if (!current) return;
        setData(counts);
        setPapers(new Map(library.papers.map((p) => [p.id, p])));
        setError(null);
      })
      .catch((err: Error) => current && setError(err.message));
    return () => {
      current = false;
    };
  }, [slug, revision]);

  if (error) {
    return (
      <p className="error" role="alert">
        {error}
      </p>
    );
  }
  if (!data) return <p className="hint">Loading…</p>;

  const open: Open = (section, key) =>
    setOpened((was) => (was?.section === section && was.key === key ? null : { section, key }));
  const list = (section: string) => {
    const shown = opened?.section === section ? lookup(data, opened) : null;
    return shown && <PaperList {...shown} papers={papers} onView={setViewing} onClose={() => setOpened(null)} />;
  };

  const { flow } = data;
  if (flow.library.count === 0) {
    return <p className="hint">Nothing to show yet: no papers are in the library.</p>;
  }
  const answered = data.answers.filter((q) => q.buckets.some((b) => b.count > 0));
  const quoted = data.quote_checks.reduce((sum, b) => sum + b.count, 0);
  const checked = quoted - (data.quote_checks.find((b) => b.key === "unchecked")?.count ?? 0);
  const excluded = excludedBucket(data).count;

  return (
    <div className="insights">
      <p className="insights-lead">
        Of <strong>{flow.library.count}</strong> papers, <strong>{flow.included.count}</strong> included,{" "}
        <strong>{excluded}</strong> excluded, <strong>{flow.unsure.count}</strong> unsure and{" "}
        <strong>{flow.undecided.count}</strong> not decided yet.
      </p>

      <section className="insights-card" aria-label="Flow of papers">
        <h2>Flow of papers</h2>
        <FlowDiagram data={data} open={open} />
        {list("flow")}
      </section>

      <div className="insights-grid">
        <ChartCard
          id="reasons"
          title="Why papers were excluded"
          note="A paper excluded under several criteria counts under each."
          empty="No paper has been excluded yet."
          buckets={data.exclusion_reasons}
          labelled={reasonLabel}
          open={open}
          list={list}
        />
        <ChartCard
          id="deciders"
          title="Who decided"
          note={deciderNote(data.deciders)}
          empty="No paper has been decided yet."
          buckets={data.deciders}
          open={open}
          list={list}
        />
        <YearsCard data={data} open={open} list={list} />
        <ChartCard
          id="sources"
          title="Where papers came from"
          empty="No papers yet."
          buckets={data.sources}
          open={open}
          list={list}
        />
        {quoted > 0 && (
          <ChartCard
            id="quotes"
            title="Do the quotes hold up?"
            note={`${checked} of ${quoted} quoted answers checked against the paper's text. Opening a bar lists the papers with such an answer.`}
            empty=""
            buckets={data.quote_checks}
            open={open}
            list={list}
          />
        )}
      </div>

      {answered.length > 0 ? (
        <>
          <h2 className="insights-subhead">What the included papers say</h2>
          <div className="insights-grid">
            {answered.map((q) => (
              <ChartCard
                key={q.question_id}
                id={q.question_id}
                title={`${q.question_id}. ${q.text}`}
                empty=""
                buckets={q.buckets}
                open={open}
                list={list}
              />
            ))}
          </div>
        </>
      ) : (
        <p className="hint">Charts of the papers' answers appear here once included papers are reviewed.</p>
      )}

      {viewing && (
        <PaperViewer key={viewing.id} slug={slug} paper={viewing} inLibrary onClose={() => setViewing(null)} />
      )}
    </div>
  );
}

function deciderNote(deciders: InsightBucket[]): string | undefined {
  const count = (key: string) => deciders.find((b) => b.key === key)?.count ?? 0;
  const checked = count("agreed") + count("changed");
  if (checked === 0) return undefined;
  return `A person checked ${checked} of the agent's decisions and changed ${count("changed")}.`;
}

// ---- the flow ---------------------------------------------------------------------------------

function FlowDiagram({ data, open }: { data: Data; open: Open }) {
  const { flow, identification: found } = data;
  const identified =
    found.records_from_databases + found.records_from_uploads + found.records_from_citation_searching;
  const excluded = excludedBucket(data);
  const line = (bucket: InsightBucket, emphasis?: string) => (
    <FlowLine key={bucket.key} bucket={bucket} emphasis={emphasis} onOpen={() => open("flow", bucket.key)} />
  );
  const reasons = [...data.exclusion_reasons].filter((b) => b.count > 0).sort((x, y) => y.count - x.count).slice(0, 3);
  const openOnes = [flow.unsure, flow.undecided].filter((b) => b.count > 0);
  return (
    <div className="prisma">
      {found.missing_plans.length > 0 && (
        <p className="flow-warning" role="note">
          The search plan file is missing (version {found.missing_plans.join(", ")}), so the database count comes
          from the log's merge record, with no breakdown by database.
        </p>
      )}
      <PrismaRow phase="Identification">
        <div className="pbox">
          <p className="pbox-head">
            <span className="flow-count">{identified}</span> Records identified
          </p>
          <ul className="pbox-parts">
            <li>
              {found.records_from_databases} from databases
            </li>
            <li>{found.records_from_uploads} uploaded</li>
            <li>{found.records_from_citation_searching} from citation searching</li>
          </ul>
        </div>
        <div className="pbox side">
          <p className="pbox-head">
            <span className="flow-count">{found.duplicates_removed}</span> Duplicates removed
          </p>
        </div>
      </PrismaRow>
      <PrismaRow phase="Screening">
        <div className="pbox">
          <FlowHead bucket={flow.library} label="Papers screened" onOpen={() => open("flow", "library")} />
          <ul className="pbox-parts">{line(flow.agent_screened)}</ul>
        </div>
        <div className="pbox side out">
          <FlowHead bucket={excluded} label="Excluded" onOpen={() => open("flow", "excluded")} />
          <ul className="pbox-parts">
            {line(flow.agent_removed, "out")}
            {line(flow.person_removed, "out")}
            {/* put back: not excluded, so it counts against the two above */}
            <FlowLine bucket={flow.person_restored} sign="−" onOpen={() => open("flow", flow.person_restored.key)} />
          </ul>
          {reasons.length > 0 && (
            <ul className="pbox-parts reasons" aria-label="Top reasons">
              {reasons.map((b) => (
                <FlowLine key={b.key} bucket={b} label={reasonLabel(b)} onOpen={() => open("flow", `reason:${b.key}`)} />
              ))}
            </ul>
          )}
        </div>
      </PrismaRow>
      <PrismaRow phase="Included" last>
        <div className="pbox kept">
          <FlowHead bucket={flow.included} label="Included" onOpen={() => open("flow", "included")} />
        </div>
        <div className="pbox side">
          {openOnes.length > 0 ? (
            <>
              <p className="pbox-title">Still open</p>
              <ul className="pbox-parts">{openOnes.map((b) => line(b))}</ul>
            </>
          ) : (
            <p className="hint">Nothing left open: every paper is decided.</p>
          )}
        </div>
      </PrismaRow>
    </div>
  );
}

/** One phase: its label, the main box (joined to the next phase's) and the side box its arrow points to. */
function PrismaRow({ phase, last = false, children }: { phase: string; last?: boolean; children: [React.ReactNode, React.ReactNode] }) {
  const [main, side] = children;
  return (
    <div className={`prisma-row${last ? " last" : ""}`} role="group" aria-label={phase}>
      <span className="prisma-phase">{phase}</span>
      <div className="prisma-main">
        {main}
        {!last && <span className="prisma-down" aria-hidden="true" />}
      </div>
      <div className="prisma-side">{side}</div>
    </div>
  );
}

/** A box's headline: its count and words, which open its papers. */
function FlowHead({ bucket, label, onOpen }: { bucket: InsightBucket; label: string; onOpen: () => void }) {
  return (
    <button
      type="button"
      className="pbox-head"
      disabled={bucket.count === 0}
      aria-label={`${label}: ${bucket.count}`}
      onClick={onOpen}
    >
      <span className="flow-count">{bucket.count}</span> {label}
    </button>
  );
}

/** One part of a box, which opens its papers. */
function FlowLine({
  bucket,
  label = bucket.label,
  emphasis,
  sign = "",
  onOpen,
}: {
  bucket: InsightBucket;
  label?: string;
  emphasis?: string;
  /** "−" for a part that takes away from its box's total. */
  sign?: string;
  onOpen: () => void;
}) {
  return (
    <li>
      <button
        type="button"
        className={`pbox-line${emphasis ? ` ${emphasis}` : ""}`}
        disabled={bucket.count === 0}
        aria-label={`${label}: ${bucket.count}`}
        onClick={onOpen}
      >
        <span className="pbox-n">
          {bucket.count > 0 ? sign : ""}
          {bucket.count}
        </span>{" "}
        {label}
      </button>
    </li>
  );
}

function share(count: number, total: number): number {
  return total === 0 ? 0 : (count / total) * 100;
}

// ---- charts -----------------------------------------------------------------------------------

function ChartCard({
  id,
  title,
  note,
  empty,
  buckets,
  labelled = (bucket) => bucket.label,
  open,
  list,
}: {
  id: string;
  title: string;
  note?: string;
  empty: string;
  buckets: InsightBucket[];
  /** The words for a bucket, wherever it is named. */
  labelled?: (bucket: InsightBucket) => string;
  open: Open;
  list: (section: string) => React.ReactNode;
}) {
  const max = Math.max(0, ...buckets.map((b) => b.count));
  return (
    <section className="insights-card" aria-label={title}>
      <h3>{title}</h3>
      {note && max > 0 && <p className="hint">{note}</p>}
      {max === 0 ? (
        <p className="hint">{empty}</p>
      ) : (
        <ul className="bars">
          {buckets.map((bucket) => (
            <li key={bucket.key}>
              <button
                type="button"
                disabled={bucket.count === 0}
                aria-label={`${labelled(bucket)}: ${bucket.count}`}
                onClick={() => open(id, bucket.key)}
              >
                <span className="bar-label">{labelled(bucket)}</span>
                <span className="bar-track" aria-hidden="true">
                  <span style={{ width: `${share(bucket.count, max)}%` }} />
                </span>
                <span className="bar-count">{bucket.count}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {list(id)}
    </section>
  );
}

/** Why a criterion excluded a paper: an inclusion criterion (I1) was not met, an exclusion one (E1) was. */
function reasonLabel({ key, label }: InsightBucket): string {
  if (/^I\d+$/.test(key)) return `Did not meet ${key}: ${label}`;
  if (/^E\d+$/.test(key)) return `${key}: ${label}`;
  return label;
}

function YearsCard({ data, open, list }: { data: Data; open: Open; list: (section: string) => React.ReactNode }) {
  const max = Math.max(0, ...data.years.map((y) => y.library.count));
  return (
    <section className="insights-card" aria-label="Publication year">
      <h3>Publication year</h3>
      <p className="bars-legend">
        <span className="swatch library" aria-hidden="true" /> In the library
        <span className="swatch included" aria-hidden="true" /> Included
      </p>
      <ul className="bars years">
        {data.years.map((row) => (
          <li key={row.year}>
            <button
              type="button"
              aria-label={`${yearLabel(row.year)}: ${row.library.count} in the library`}
              onClick={() => open("years", `${row.year}:library`)}
            >
              <span className="bar-label">{yearLabel(row.year)}</span>
              <span className="bar-track" aria-hidden="true">
                <span style={{ width: `${share(row.library.count, max)}%` }} />
                <span className="included" style={{ width: `${share(row.included.count, max)}%` }} />
              </span>
              <span className="bar-count">{row.library.count}</span>
            </button>
            <button
              type="button"
              className="year-included"
              disabled={row.included.count === 0}
              aria-label={`${yearLabel(row.year)}: ${row.included.count} included`}
              onClick={() => open("years", `${row.year}:included`)}
            >
              {row.included.count} incl.
            </button>
          </li>
        ))}
      </ul>
      {list("years")}
    </section>
  );
}

// ---- the papers behind a number ----------------------------------------------------------------

function PaperList({
  title,
  ids,
  papers,
  onView,
  onClose,
}: {
  title: string;
  ids: readonly string[];
  papers: Map<string, Paper>;
  onView: (paper: Paper) => void;
  onClose: () => void;
}) {
  return (
    <div className="insights-papers" role="region" aria-label={`Papers: ${title}`}>
      <div className="insights-papers-head">
        <strong>
          {title} ({ids.length})
        </strong>
        <button type="button" className="secondary" onClick={onClose}>
          Close
        </button>
      </div>
      <ul>
        {ids.map((id) => {
          const paper = papers.get(id);
          return (
            <li key={id}>
              {paper ? (
                <button type="button" className="link" onClick={() => onView(paper)}>
                  {paper.title}
                </button>
              ) : (
                id
              )}
              {paper?.year ? <span className="hint"> · {paper.year}</span> : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
