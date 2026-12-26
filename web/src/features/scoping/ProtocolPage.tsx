// The protocol page (H13-7b): every version of a review's protocol, who drafted, wrote, adopted
// or amended it, what each stage recorded under it, and whether those records still count under
// the version in force. Read-only: the Scoping page edits and amends. Its address is
// /reviews/<slug>/protocol; the data is GET /projects/{slug}/protocol/versions.
import { useId, useState } from "react";
import "./ProtocolPage.css";
import { api, type ProtocolAct, type ProtocolVersionHistory, type RecordSplit } from "../../api";
import { useLoad } from "../../data/useLoad";
import ProtocolDocument from "./ProtocolDocument";
import { linkProps } from "../../routes";
import { stageLabel } from "../../stages";

/** "In force", "Adopted earlier" or "Draft, never adopted". */
export function versionState(version: ProtocolVersionHistory): string {
  if (version.in_force) return "In force";
  return version.adopted ? "Adopted earlier" : "Draft, never adopted";
}

/** What an amendment changed, in a few words: "the review question; I2 added, Q3 changed". */
export function changeSummary(amendment: NonNullable<ProtocolVersionHistory["amendment"]>): string {
  const { changes } = amendment;
  const parts: string[] = [];
  if (changes.review_question) parts.push("the review question");
  const items = [...(changes.research_questions ?? []), ...changes.criteria, ...changes.questions];
  if (items.length > 0) parts.push(items.map((item) => `${item.id} ${item.change}`).join(", "));
  if (changes.other) parts.push("other details");
  return parts.join("; ");
}

/** What the stages recorded under a version, one line per stage that recorded anything. */
export function recordLines(records: ProtocolVersionHistory["records"]): string[] {
  const split = (made: RecordSplit, what: string): string[] => {
    const parts = [
      made.agent > 0 ? `${made.agent} by the agent` : "",
      made.people > 0 ? `${made.people} by people` : "",
    ].filter(Boolean);
    return parts.length > 0 ? [`${what}: ${parts.join(", ")}`] : [];
  };
  return [
    ...(records.searches > 0 ? [`Gather: ${records.searches} ${records.searches === 1 ? "search" : "searches"}`] : []),
    ...split(records.screening, "Title and abstract decisions"),
    ...split(records.fulltext, "Full-text decisions"),
    ...split(records.answers, "Review answers"),
    ...split(records.appraisals, "Appraisal judgements"),
  ];
}

/** Whether an earlier version's records still count under the version in force, in sentences;
 * empty for the version in force and for a draft that was never adopted. */
export function standing(version: ProtocolVersionHistory): string[] {
  const counts = version.counts_now;
  if (version.in_force || counts === null) return [];
  const { screening, fulltext, answers } = version.records;
  const made = (split: RecordSplit) => split.agent + split.people > 0;
  const lines: string[] = [];
  // only about records it has; and no cause is given, since the server also says "no" for a
  // version whose text it cannot read
  if (made(screening) || made(fulltext)) {
    lines.push(
      counts.screening
        ? "Its screening decisions still count under the version in force."
        : "Its screening decisions no longer count under the version in force.",
    );
  }
  if (made(answers)) {
    lines.push(
      counts.answers === "all"
        ? "Its answers still count under the version in force."
        : counts.answers === "none"
          ? "Its answers no longer count under the version in force."
          : `Its answers to ${counts.questions.join(", ")} still count under the version in force; its answers to the other questions no longer do.`,
    );
  }
  return lines;
}

/** The versions as the page lists them: the one in force first, then the others newest first
 * (a draft made after a go-back is newer than the version in force, and is not the one to read
 * first). */
export function listed(versions: ProtocolVersionHistory[]): ProtocolVersionHistory[] {
  const newest = [...versions].sort((a, b) => b.version - a.version);
  return [...newest.filter((v) => v.in_force), ...newest.filter((v) => !v.in_force)];
}

function When({ act }: { act: ProtocolAct }) {
  return <time dateTime={act.time}>{new Date(act.time).toLocaleString()}</time>;
}

export default function ProtocolPage({ slug }: { slug: string }) {
  const loaded = useLoad(`protocol-versions:${slug}`, () => api.protocolVersions(slug));
  const back = { name: "review", slug, stage: null } as const;
  const versions = loaded.data ? listed(loaded.data.versions) : null;
  return (
    // the app's body does not scroll: the page is its own scrolling area, as a stage's is
    <main className="protocol-page">
      <div className="protocol-column">
      <header className="protocol-page-head">
        <p className="eyebrow">
          <a {...linkProps(back)}>Back to the review</a>
        </p>
        <h1>Protocol</h1>
        <p className="lead">
          Every version of this review's protocol, who made it, and what each stage recorded under it.
        </p>
      </header>
      {loaded.error && (
        <p className="error" role="alert">
          {loaded.error}
        </p>
      )}
      {versions === null ? (
        !loaded.error && <p className="quiet">Loading…</p>
      ) : versions.length === 0 ? (
        <p className="quiet">
          This review has no protocol yet. It is drafted or written on the{" "}
          <a {...linkProps({ name: "review", slug, stage: "scoping" })}>Scoping page</a>.
        </p>
      ) : (
        <ol className="protocol-versions" aria-label="Protocol versions, the one in force first">
          {versions.map((version) => (
            <Version key={version.version} slug={slug} version={version} />
          ))}
        </ol>
      )}
      </div>
    </main>
  );
}

function Version({ slug, version }: { slug: string; version: ProtocolVersionHistory }) {
  const [reading, setReading] = useState(false);
  const id = useId();
  const text = useLoad(reading ? `protocol-version:${slug}:${version.version}` : null, () =>
    api.protocolVersion(slug, version.version),
  );
  const records = recordLines(version.records);
  const amendment = version.amendment;
  return (
    <li className={`protocol-version${version.in_force ? " in-force" : ""}`}>
      <section aria-labelledby={id}>
        <div className="protocol-version-head">
          <h2 id={id}>Version {version.version}</h2>
          <span className={`pill ${version.in_force ? "approved" : ""}`}>{versionState(version)}</span>
          <button type="button" aria-expanded={reading} onClick={() => setReading((on) => !on)}>
            {reading ? "Hide this version" : "Read this version"}
          </button>
        </div>
        <ul className="protocol-acts" aria-label={`How version ${version.version} came about`}>
          {version.drafted && (
            <li>
              Drafted by the scoping agent · <When act={version.drafted} />
            </li>
          )}
          {version.edited && (
            <li>
              {version.written ? "Written" : "Edited"} by {version.edited.by ?? "a person"} · <When act={version.edited} />
            </li>
          )}
          {version.adopted_by && (
            <li>
              Adopted by {version.adopted_by.by ?? "a person"} · <When act={version.adopted_by} />
            </li>
          )}
          {amendment && (
            <li>
              Amended from version {amendment.from_version} by {amendment.by}
              {version.amended && (
                <>
                  {" · "}
                  <When act={version.amended} />
                </>
              )}
              <span className="protocol-reason">Reason: {amendment.reason}</span>
              {changeSummary(amendment) && <span className="protocol-reason">Changed: {changeSummary(amendment)}</span>}
              {amendment.went_back_to && (
                <span className="protocol-reason">
                  The change touched {stageLabel(amendment.went_back_to)}, so the review went back there.
                </span>
              )}
            </li>
          )}
        </ul>
        <h3>What was recorded under it</h3>
        {records.length === 0 ? (
          <p className="quiet">Nothing was recorded under this version.</p>
        ) : (
          <ul className="protocol-records">
            {records.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
        {standing(version).map((line) => (
          <p key={line} className="protocol-standing">
            {line}
          </p>
        ))}
        {reading &&
          (text.error ? (
            <p className="error" role="alert">
              {text.error}
            </p>
          ) : text.data === null ? (
            <p className="quiet">Loading…</p>
          ) : (
            <ProtocolDocument title="Protocol" version={version.version} text={text.data.text} />
          ))}
      </section>
    </li>
  );
}
