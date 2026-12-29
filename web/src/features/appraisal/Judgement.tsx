// One judgement of the Appraisal page, wherever it stands (beside the table, beside its paper):
// what it rests on, to read, and the form for a person's own.
import type { ReactNode } from "react";
import type { AppraisalRecord, AppraisalTool, Paper } from "../../api";
import { CHECK_HELP, CHECK_WORDS } from "../../reviewView";
import { failed, isGap, isOpen, needsQuote, type OverrideDraft, type OverrideInput } from "./appraisalView";

/** What a judgement rests on, to read: the answer, its reason, its quote and the quote's check, who
 * made it, and what a person had decided before this draft (#395), with `start` under that. */
export function JudgementFacts({ tool, record, papers, start }: { tool: AppraisalTool; record: AppraisalRecord; papers: Map<string, Paper>; start?: ReactNode }) {
  const gap = isGap(record);
  const labelOf = (id: string) => tool.answers.find((a) => a.id === id)?.label ?? id;
  const label = labelOf(record.judgement);
  // shown only beside the agent's new draft
  const earlier = isOpen(record) ? (record.earlier ?? null) : null;
  const earlierLabel = earlier ? labelOf(earlier.judgement) : "";
  const earlierReport = earlier?.paper_id ?? null;
  const sameAnswer = earlier !== null && !gap && earlier.judgement === record.judgement;
  return (
    <>
      {gap ? (
        <>
          <p className="screen-flags">
            <span className="chip warn">The agent could not judge this</span>
          </p>
          <p>
            Why: {record.reason}. Give your own judgement with a reason, and a quote and page when the answer needs
            one.
          </p>
        </>
      ) : (
        <>
          {isOpen(record) && (
            <p className="screen-flags">
              <span className="chip warn">Needs your check</span>
            </p>
          )}
          <p className="answer-text">{label}</p>
          <p>{record.reason}</p>
        </>
      )}
      {gap ? null : record.quote !== null ? (
        <blockquote className="quote">
          “{record.quote}”<span className="hint"> p. {record.page}</span>
        </blockquote>
      ) : (
        <p className="hint">
          No quote: the agent found this not reported in the paper. Confirm it if the paper indeed says nothing on it,
          or give your own judgement.
        </p>
      )}
      {!gap && record.quote_check && (
        <p className={`check-line ${record.quote_check}`}>
          <span className={`qc ${record.quote_check}`}>{CHECK_WORDS[record.quote_check]}</span> {CHECK_HELP[record.quote_check]}
        </p>
      )}
      <p className="hint" hidden={gap}>
        {isOpen(record) ? "The agent's judgement. Not checked by a person yet." : `${record.confirms ? "Confirmed" : "Judged"} by ${record.by}.`}
      </p>
      {earlier && (
        <section className="earlier-judgement" aria-label="The judgement before this draft">
          <h3>Before this draft: {earlierLabel}</h3>
          <p className="hint">
            {earlier.confirmed ? `${earlier.by} confirmed the agent's draft of the time` : `${earlier.by}'s own judgement`},{" "}
            <time dateTime={earlier.at}>{new Date(earlier.at).toLocaleDateString()}</time>. The agent has judged this
            study again since, so it no longer counts.{" "}
            {gap ? "" : sameAnswer ? "The new draft gives the same answer." : "The new draft gives a different answer."}
          </p>
          <p>{earlier.reason}</p>
          {earlier.quote !== null && (
            <blockquote className="quote">
              “{earlier.quote}”
              <span className="hint">
                {" "}
                p. {earlier.page}
                {earlierReport !== null && earlierReport !== record.paper_id ? `, ${papers.get(earlierReport)?.title ?? earlierReport}` : ""}
              </span>
            </blockquote>
          )}
          {earlier.quote !== null && earlier.quote_check && (
            <p className={`check-line ${earlier.quote_check}`}>
              <span className={`qc ${earlier.quote_check}`}>{CHECK_WORDS[earlier.quote_check]}</span> when it was checked
              against that report.
            </p>
          )}
          {start}
        </section>
      )}
    </>
  );
}

/** A person's own judgement: the answer and why, with a quote and its page when the answer needs
 * one. ``onDraft(null)`` closes it. */
export function OverrideForm({
  tool,
  reports,
  papers,
  draft,
  onDraft,
  report,
  onReport,
  disabled,
  onSave,
}: {
  tool: AppraisalTool;
  /** The study's reports; the quote is from one of them. */
  reports: string[];
  papers: Map<string, Paper>;
  draft: OverrideDraft;
  onDraft: (draft: OverrideDraft | null) => void;
  /** The report on show, which a quote is taken from. */
  report: string;
  onReport: (id: string) => void;
  disabled: boolean;
  onSave: (input: OverrideInput) => void;
}) {
  const quoted = needsQuote(tool, draft);
  const ready =
    draft.judgement !== "" && draft.reason.trim() !== "" && (!quoted || (draft.quote.trim() !== "" && (draft.page ?? 0) >= 1));

  function save() {
    if (!ready) return;
    onSave({
      judgement: draft.judgement,
      reason: draft.reason.trim(),
      quote: quoted ? draft.quote.trim() : null,
      paper: quoted ? report : null,
      page: quoted ? draft.page : null,
    });
  }

  return (
    <form
      className="correction"
      aria-label="Your judgement"
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled) save();
      }}
    >
      <label>
        Judgement
        <select aria-label="Judgement" value={draft.judgement} onChange={(e) => onDraft({ ...draft, judgement: e.target.value })}>
          <option value="">Choose…</option>
          {tool.answers.map((a) => (
            <option key={a.id} value={a.id}>
              {a.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Reason (required)
        <textarea aria-label="Reason (required)" rows={3} value={draft.reason} onChange={(e) => onDraft({ ...draft, reason: e.target.value })} />
      </label>
      {quoted && (
        <>
          {reports.length > 1 && (
            <label>
              Report
              <select aria-label="Report" value={report} onChange={(e) => onReport(e.target.value)}>
                {reports.map((id) => (
                  <option key={id} value={id}>
                    {papers.get(id)?.title ?? id}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Quote
            <textarea aria-label="Quote" rows={3} value={draft.quote} onChange={(e) => onDraft({ ...draft, quote: e.target.value })} />
          </label>
          <label className="page-field">
            Page
            <input
              aria-label="Page"
              type="number"
              min={1}
              value={draft.page ?? ""}
              onChange={(e) => onDraft({ ...draft, page: e.target.value === "" ? null : Number(e.target.value) })}
            />
          </label>
        </>
      )}
      <p className="hint">
        {quoted
          ? "This answer rests on what the paper says: give the quote and its page. It is checked against the report shown."
          : "Say why. Your judgement is recorded with your name."}
      </p>
      <div className="actions">
        <button type="submit" disabled={!ready || disabled}>
          Save my judgement
        </button>
        <button type="button" className="secondary" onClick={() => onDraft(null)}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** A cell of the grid: the answer, with a mark for a failed quote check or one not reported. The
 * colour follows yes and no, the answers both tools share; the word says it too. */
export function CellFace({ record: r, label }: { record: AppraisalRecord; label: string }) {
  const tone = isGap(r) ? "gap" : r.judgement === "yes" || r.judgement === "no" ? r.judgement : "other";
  const mark = isGap(r) ? null : failed(r) ? "!" : r.quote === null ? "n/r" : null;
  return (
    <span className={`verdict ${tone}`}>
      <span className="cell-answer" aria-hidden={isGap(r) || undefined}>
        {isGap(r) ? "?" : label}
      </span>
      {mark && (
        <span className={`cell-mark${mark === "!" ? " bad" : ""}`} aria-hidden="true">
          {mark}
        </span>
      )}
    </span>
  );
}

/** Take a person's earlier judgement as the start of their new one. */
export function StartFrom({ disabled, typed, onStart }: { disabled: boolean; typed: boolean; onStart: () => void }) {
  return (
    <button
      type="button"
      className="secondary small"
      // it would replace what the person has typed in their own form
      disabled={disabled || typed}
      title={typed ? "Clear what you have typed in your judgement first." : undefined}
      onClick={onStart}
    >
      Start from it
    </button>
  );
}
