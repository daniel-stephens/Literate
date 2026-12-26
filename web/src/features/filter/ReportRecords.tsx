// A full-text report's records beside its decision (H8-3): whether it was retrieved, and the
// study it belongs to. A report that cannot be had is marked not retrieved with a reason, which is
// neither an assessment nor an exclusion (PRISMA 2020 flow diagram). Reports of one study, such as
// a preprint and its journal version, are linked under a primary report and count once (PRISMA
// 2020 glossary).
import { useState } from "react";
import type { FulltextRow } from "./fulltextView";
import { MAX_REASON } from "./reasonLines";

interface Common {
  row: FulltextRow;
  /** At filter.fulltext and not approved: the person may change it. */
  editable: boolean;
  named: boolean;
  busy: boolean;
}

/** Where the report's full text stands, and Mark not retrieved (or retrieved after all). */
export function Retrieval({
  row,
  editable,
  named,
  busy,
  onSave,
}: Common & { onSave: (value: "retrieved" | "not_retrieved", reason: string) => void }) {
  const [marking, setMarking] = useState(false);
  const [markReason, setMarkReason] = useState("");
  const gone = row.retrieval === "not_retrieved";
  return (
    <section className="retrieval" aria-label="Retrieval">
      <h3>Retrieval</h3>
      <p>
        {gone
          ? "Marked not retrieved: it is not assessed, and not counted as excluded."
          : row.retrieval === "waiting"
            ? "No full text yet. Upload the PDF on the Gather page, or mark the report not retrieved."
            : "The full text is in the library."}
      </p>
      {editable && !marking && (
        <button type="button" className="secondary small" disabled={!named || busy} onClick={() => setMarking(true)}>
          {gone ? "Mark retrieved after all" : "Mark not retrieved"}
        </button>
      )}
      {editable && marking && (
        <form
          className="decide-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (named && !busy && markReason.trim()) onSave(gone ? "retrieved" : "not_retrieved", markReason.trim());
          }}
        >
          <label className="reason-field">
            {gone ? "Why it is retrieved now" : "Why it could not be retrieved"}
            <textarea
              rows={2}
              maxLength={MAX_REASON}
              value={markReason}
              placeholder="For example: no access through the library, and the authors did not reply."
              onChange={(e) => setMarkReason(e.target.value)}
            />
          </label>
          <div className="actions">
            <button type="submit" disabled={!named || busy || markReason.trim() === ""}>
              {gone ? "Mark retrieved" : "Mark not retrieved"}
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                setMarking(false);
                setMarkReason("");
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      )}
    </section>
  );
}

/** The study the report belongs to, and Link to study: the other reports and the primary one. */
export function StudyLink({
  row,
  rows,
  editable,
  named,
  busy,
  onLink,
}: Common & { rows: FulltextRow[]; onLink: (reports: string[], primary: string) => void }) {
  const [linking, setLinking] = useState(false);
  const [others, setOthers] = useState<string[]>(row.linked);
  const [primary, setPrimary] = useState(row.primaryReport);
  const title = (id: string) =>
    rows.find((r) => r.paper.id === id)?.paper.title ??
    row.unlisted?.[id] ??
    rows.map((r) => r.unlisted?.[id]).find(Boolean) ??
    id;
  // reports of this study that are not sought at full text (#853): they are offered too, so the
  // person can keep them in the link or take them out
  const unlisted = Object.entries(row.unlisted ?? {});
  // a report ticked here may be linked with reports not at full text: they are offered too, as a
  // link that left them out would be refused (#853)
  const theirs = Object.fromEntries(
    rows.filter((r) => others.includes(r.paper.id)).flatMap((r) => Object.entries(r.unlisted ?? {})),
  );
  const offered = [...unlisted, ...Object.entries(theirs).filter(([id]) => !(row.unlisted ?? {})[id] && id !== row.paper.id)];
  const chosen = [row.paper.id, ...others];
  // the primary report the form will send: the one chosen, or this report once that is unticked
  const lead = chosen.includes(primary) ? primary : row.paper.id;
  // the link as it stands already: saving it again would change nothing
  const same =
    lead === row.primaryReport && others.length === row.linked.length && others.every((id) => row.linked.includes(id));
  // with every other report unticked, saving takes this report out of its study
  const canLink = named && !busy && (others.length > 0 || row.linked.length > 0) && !same;
  return (
    <section className="study" aria-label="Study">
      <h3>Study</h3>
      {row.linked.length === 0 ? (
        <p className="quiet">Not linked to other reports: it is a study of its own.</p>
      ) : (
        <p>
          One of {row.linked.length + 1} reports of one study, counted once. Primary report:{" "}
          {row.primary ? "this one" : title(row.primaryReport)}. Other reports:{" "}
          {row.linked.filter((id) => id !== row.primaryReport).map(title).join("; ") || "none besides the primary"}.
        </p>
      )}
      {editable && !linking && (rows.length > 1 || unlisted.length > 0) && (
        <button type="button" className="secondary small" disabled={!named || busy} onClick={() => setLinking(true)}>
          Link to study
        </button>
      )}
      {editable && linking && (
        <form
          className="decide-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (canLink) onLink(chosen, lead);
          }}
        >
          <p className="hint">
            Choose the other reports of the same study, such as its preprint and its journal version. A report already
            in another study moves to this one. Untick a report to take it out of this study.
          </p>
          <fieldset className="criteria-pick">
            <legend>Other reports of the same study</legend>
            {rows
              .filter((r) => r.paper.id !== row.paper.id)
              .map((r) => (
                <label key={r.paper.id}>
                  <input
                    type="checkbox"
                    checked={others.includes(r.paper.id)}
                    onChange={(e) =>
                      setOthers(e.target.checked ? [...others, r.paper.id] : others.filter((x) => x !== r.paper.id))
                    }
                  />
                  {r.paper.title}
                </label>
              ))}
            {offered.map(([id, name]) => (
              <label key={id}>
                <input
                  type="checkbox"
                  checked={others.includes(id)}
                  onChange={(e) => setOthers(e.target.checked ? [...others, id] : others.filter((x) => x !== id))}
                />
                {name} <span className="hint">(not at full text)</span>
              </label>
            ))}
          </fieldset>
          <fieldset className="criteria-pick">
            <legend>Primary report</legend>
            {chosen.map((id) => (
              <label key={id}>
                <input type="radio" name="primary" checked={lead === id} onChange={() => setPrimary(id)} />
                {title(id)}
              </label>
            ))}
          </fieldset>
          <div className="actions">
            <button type="submit" disabled={!canLink}>
              {others.length === 0 && row.linked.length > 0 ? "Take this report out of the study" : "Link the reports"}
            </button>
            <button type="button" className="secondary" onClick={() => setLinking(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
