// The Appraisal page study by study (#1026): the studies, the paper in hand at the quote, and the
// study's judgements beside it, each confirmed or changed where it stands. The columns are the Review
// workspace's (index.css, `.workspace-columns`): the list, or the drop-down where there is no room.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { AppraisalStudy, AppraisalTool, Paper } from "../../api";
import PaperSource from "../../PaperSource";
import WorkList, { WorkPicker, type WorkItem } from "../../components/WorkList";
import { CellFace, JudgementFacts, OverrideForm, StartFrom } from "./Judgement";
import { criterionOf, draftOf, inToolOrder, isGap, isOpen, isTyped, needsQuote, quoteFact, studyMark, studyState, type OverrideDraft, type OverrideInput, type Ref } from "./appraisalView";

interface Props {
  slug: string;
  tool: AppraisalTool;
  /** The studies in the page's order, which a save keeps. */
  rows: AppraisalStudy[];
  papers: Map<string, Paper>;
  title: (study: AppraisalStudy) => string;
  /** The study in hand, and the item of its judgement in hand. */
  study: AppraisalStudy;
  item: string;
  /** Counts the clicks on "Go to the next": each puts the focus on the judgement in hand. */
  asked: number;
  editable: boolean;
  named: boolean;
  busy: boolean;
  canConfirm: boolean;
  /** Why the server refused to confirm the judgement in hand. */
  refused: string | null;
  /** What concerns the whole study: its design, and confirming the rest of it. */
  more: ReactNode;
  onChoose: (ref: Ref) => void;
  /** Told when a form is open, which holds the study in place. */
  onEditing: (open: boolean) => void;
  /** Resolves to the server's refusal, or null. */
  onConfirm: () => Promise<string | null>;
  /** Records the person's own judgement of ``item``. */
  onOverride: (item: string, input: OverrideInput) => Promise<string | null>;
}

export default function StudyReview({ rows, study, ...rest }: Props) {
  const { title, tool, item, busy, asked, onChoose, onEditing } = rest;
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    onEditing(editing);
    return () => onEditing(false);
  }, [editing, onEditing]);
  // a study with no judgement has nothing to show here: the table says it is not appraised
  const items = useMemo<WorkItem[]>(() => rows.filter((s) => s.judgements.length > 0).map((s) => {
    const state = studyMark(s);
    return { id: s.study_id, title: title(s), note: null, needs: s.judgements.some(isOpen), flags: { problem: "● ⚠ ", needs: "● ", done: "", none: "" }[state.mark], ...state };
  }), [rows, title]);
  // focus on the judgement in hand: here, not in the panes, which are drawn anew for another study
  const box = useRef<HTMLDivElement>(null);
  const pressed = useRef(false); // a save from the panes takes its button away, and the focus with it
  const wasAsked = useRef(asked);
  const record = study.judgements.find((r) => r.item_id === item);
  const shown = useRef(record?.id);
  useEffect(() => {
    const question = box.current?.querySelector<HTMLElement>('.paper-question[aria-pressed="true"]');
    const lost = document.activeElement === null || document.activeElement === document.body;
    const toFocus = asked !== wasAsked.current || (pressed.current && lost);
    if (toFocus) {
      question?.focus({ preventScroll: true });
      pressed.current = false;
    }
    // the whole judgement, down to Confirm; not on opening the page, which starts at its top
    if (toFocus || record?.id !== shown.current) question?.closest("li")?.scrollIntoView?.({ block: "nearest" });
    shown.current = record?.id;
    wasAsked.current = asked;
  }, [asked, study.study_id, record?.id]);
  /** Open a study on its first judgement that needs the person, else its first. */
  const choose = (id: string) => {
    const next = rows.find((s) => s.study_id === id);
    if (!next) return;
    const records = inToolOrder(tool, next);
    onChoose({ study: id, item: (records.find(isOpen) ?? records[0])?.item_id ?? "" });
  };
  const picker = { items, chosen: study.study_id, held: editing || busy, onChoose: choose };
  return (
    <div className="paper-workspace" ref={box}>
      <WorkPicker one="study" many="studies" {...picker} />
      {editing && <p className="hint">Save or cancel your judgement to change study.</p>}
      <div className="workspace-columns">
        <WorkList label="Study list" one="study" many="studies" {...picker} />
        <StudyPanes key={study.study_id} study={study} onOpen={setEditing} onPressed={(on) => (pressed.current = on)} {...rest} />
      </div>
      <p className="hint keys">
        <kbd>j</kbd> <kbd>k</kbd> next / previous judgement that needs you · <kbd>c</kbd> confirm
      </p>
    </div>
  );
}

function StudyPanes({
  slug,
  tool,
  papers,
  title,
  study,
  item,
  editable,
  named,
  busy,
  canConfirm,
  refused,
  more,
  onChoose,
  onOpen,
  onPressed,
  onConfirm,
  onOverride,
}: Omit<Props, "rows" | "onEditing" | "asked"> & {
  onOpen: (open: boolean) => void;
  /** Told when a save starts from a button here, and when it was refused. */
  onPressed: (on: boolean) => void;
}) {
  const records = inToolOrder(tool, study);
  // the draft belongs to the item it was opened on, which stays in hand while the form is open
  const [draft, setDraft] = useState<(OverrideDraft & { of: string }) | null>(null);
  const [taken, setTaken] = useState<string | null>(null); // another report of the study, for a quote
  const [unsaved, setUnsaved] = useState<string | null>(null); // why the server refused the person's own
  const [shownPage, setShownPage] = useState(1);
  const form = editable ? draft : null; // approved elsewhere: nothing is left to save
  const record = records.find((r) => r.item_id === (form?.of ?? item)) ?? records[0];
  const open = form !== null;
  useEffect(() => {
    onOpen(open);
    return () => onOpen(false);
  }, [open, onOpen]);
  const report = (open ? taken : null) ?? record.paper_id;

  const close = () => {
    setDraft(null);
    setTaken(null);
    setUnsaved(null);
  };
  async function save(of: string, input: OverrideInput) {
    onPressed(true);
    const why = await onOverride(of, input);
    if (why === null) return close();
    onPressed(false);
    setUnsaved(why);
  }

  return (
    <div className="workspace-panes">
      <div className="workspace-paper">
        <PaperSource
          key={report}
          slug={slug}
          paper={papers.get(report) ?? { id: report, title: report }}
          answer={quoteFact(tool, record, report)}
          choice={`${record.id} ${report}`}
          canTake={editable && needsQuote(tool, form)}
          named={named}
          onShown={setShownPage}
          onTake={(text, page) => setDraft((now) => (now ? { ...now, quote: text, page } : now))}
        />
      </div>
      <section className="workspace-answers" aria-label={`Judgements of ${title(study)}`}>
        <header>
          <h3>{title(study)}</h3>
          <p className="queue-meta">
            {study.design ?? "No design yet"} · {studyState(study)}
          </p>
          <div className="study-beside">{more}</div>
        </header>
        <ol className="paper-answers">
          {records.map((r) => {
            const here = r === record;
            return (
              <li key={r.item_id} className={`paper-answer${isOpen(r) ? " needs" : ""}${here ? " focused" : ""}`}>
                <div className="judgement-line">
                  <button
                    type="button"
                    className="paper-question"
                    aria-pressed={here}
                    disabled={open && !here}
                    onClick={() => onChoose({ study: study.study_id, item: r.item_id })}
                  >
                    <span className="crit-id">{r.item_id}</span> {criterionOf(tool, r).text}
                    {isOpen(r) && <span className="visually-hidden"> (needs your check)</span>}
                  </button>
                  {!here && <CellFace record={r} label={tool.answers.find((a) => a.id === r.judgement)?.label ?? r.judgement} />}
                </div>
                {here && (
                  <>
                    <JudgementFacts
                      tool={tool}
                      record={r}
                      papers={papers}
                      start={
                        editable &&
                        r.earlier && (
                          <StartFrom
                            disabled={!named || busy}
                            typed={isTyped(form)}
                            onStart={() => {
                              if (!r.earlier) return;
                              setUnsaved(null);
                              // the quote belongs to the report it was taken from, which the save cites
                              setTaken(r.earlier.quote !== null ? r.earlier.paper_id : null);
                              setDraft({ ...draftOf(r.earlier, shownPage), of: r.item_id });
                            }}
                          />
                        )
                      }
                    />
                    {(unsaved ?? refused) && (
                      <p className="error" role="alert">
                        {unsaved ?? refused}
                      </p>
                    )}
                    {form ? (
                      <OverrideForm
                        tool={tool}
                        reports={study.report_ids}
                        papers={papers}
                        draft={form}
                        onDraft={(next) => (next === null ? close() : setDraft({ ...next, of: form.of }))}
                        report={report}
                        onReport={setTaken}
                        disabled={!named || busy}
                        onSave={(input) => void save(form.of, input)}
                      />
                    ) : (
                      editable && (
                        <div className="actions">
                          {isOpen(r) && !isGap(r) && (
                            <button
                              type="button"
                              className="approve small"
                              disabled={!canConfirm}
                              onClick={() => {
                                onPressed(true);
                                void onConfirm().then((why) => {
                                  if (why !== null) onPressed(false);
                                });
                              }}
                            >
                              Confirm <kbd aria-hidden="true">c</kbd>
                            </button>
                          )}
                          <button
                            type="button"
                            className="secondary small"
                            disabled={!named || busy}
                            onClick={() => setDraft({ of: r.item_id, judgement: "", reason: "", quote: r.quote ?? "", page: r.page ?? shownPage })}
                          >
                            {isGap(r) ? "Give your judgement" : "Change it"}
                          </button>
                        </div>
                      )
                    )}
                  </>
                )}
              </li>
            );
          })}
        </ol>
      </section>
    </div>
  );
}
