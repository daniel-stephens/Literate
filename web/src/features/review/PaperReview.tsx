// The Review workspace (H5-10): one paper at a time, its own text on the left and the agent's
// suggested answers on the right, and the list of papers beside them where there is room (#1013;
// index.css shows the list or the drop-down, by the page's width). Each answer is accepted, edited or marked not reported where it stands.
// Choosing an answer finds its quote in the paper; text selected there can become a person's quote.
// An agent answer on a calibration paper stays hidden until the person answers or asks to see it
// (SPEC §2 rule 5).
import { useEffect, useRef, useState, type RefObject } from "react";
import { useVisibleRows } from "../../components/visibleRows";
import { Correction, Note, type AnswerInput } from "./EvidencePanel";
import PaperSource from "../../PaperSource";
import { CHECK_HELP, CHECK_WORDS, FAILED, needsFirst, nextCell, paperState, type AnswerFact, type Cell, type CellRef, type PaperOnScreen, type ReviewRow } from "../../reviewView";

interface Actions {
  slug: string;
  person: string;
  editable: boolean;
  named: boolean;
  busy: boolean;
  /** Each resolves to the error to show beside the answer, or null when it was saved. */
  onVerify: (cell: CellRef) => Promise<string | null>;
  onSave: (cell: CellRef, input: AnswerInput) => Promise<string | null>;
}

/**
 * ``rows`` with what needs the person first, in an order that stays: a save changes a paper's state,
 * not its place. It is worked out again when a paper starts to need the person (a run ended).
 */
function useSteadyOrder(rows: ReviewRow[]): ReviewRow[] {
  const [order, setOrder] = useState(() => ({ ids: needsFirst(rows).map((r) => r.paper.id), needed: needing(rows) }));
  const now = needing(rows);
  if ([...now].some((id) => !order.needed.has(id))) setOrder({ ids: needsFirst(rows).map((r) => r.paper.id), needed: now });
  else if (now.size < order.needed.size) setOrder({ ids: order.ids, needed: now }); // checked: it may need them again later
  const place = new Map(order.ids.map((id, i) => [id, i]));
  const at = (r: ReviewRow) => place.get(r.paper.id) ?? order.ids.length; // a paper included since goes last
  return [...rows].sort((x, y) => at(x) - at(y));
}
const needing = (rows: ReviewRow[]): ReadonlySet<string> => new Set(rows.filter((r) => r.needsYou).map((r) => r.paper.id));

/** The workspace over ``rows``; the first paper that needs the person opens first. */
export default function PaperReview({
  rows: given,
  asked = 0,
  onEditing,
  onPaper,
  ...actions
}: {
  rows: ReviewRow[];
  /** Counts the person's clicks on "Go to the next": each opens the next answer that needs them. */
  asked?: number;
  onEditing?: (open: boolean) => void;
  /** Told the paper on show, and null when none is any more. */
  onPaper?: (paper: PaperOnScreen | null) => void;
} & Actions) {
  const rows = useSteadyOrder(given);
  // pinned once: a save must not move the person to whichever paper needs them next
  const [chosen, setChosen] = useState(() => (rows.find((r) => r.needsYou) ?? rows[0])?.paper.id ?? null);
  const [locked, setLocked] = useState(false); // an open edit holds the paper in place
  const [noteHeld, setNoteHeld] = useState(false); // and so does a note typed and not saved (#316)
  useEffect(() => {
    onEditing?.(locked || noteHeld);
  }, [locked, noteHeld, onEditing]);
  const row = rows.find((r) => r.paper.id === chosen) ?? rows[0]; // a paper no longer included
  const held = locked || noteHeld || actions.busy; // a refused save must find its answer still on screen
  const [focus, setFocus] = useState<CellRef | null>(null); // the question in hand, the first when not chosen
  const question = row && focus?.paper === row.paper.id ? focus.question : (row?.cells[0]?.question.id ?? "");
  const [seen, setSeen] = useState(asked);
  if (asked !== seen) {
    setSeen(asked);
    const next = row && !held ? nextCell(rows, { paper: row.paper.id, question }, null) : null;
    if (next) {
      setChosen(next.paper);
      setFocus(next);
    }
  }
  const workspace = useRef<HTMLDivElement>(null);
  const wasAsked = useRef(asked);
  useEffect(() => {
    if (asked === wasAsked.current) return;
    wasAsked.current = asked;
    workspace.current?.querySelector<HTMLElement>('.paper-question[aria-pressed="true"]')?.focus(); // scrolls to it too
  }, [asked]);
  const id = row?.paper.id;
  const title = row?.paper.title;
  const withheld = row?.chatWithheld ?? false;
  useEffect(() => {
    if (id === undefined || title === undefined) return;
    onPaper?.({ id, title, withheld });
    return () => onPaper?.(null);
  }, [id, title, withheld, onPaper]);
  if (!row) return null;
  const index = rows.indexOf(row);
  const go = (next: number) => setChosen(rows[next].paper.id);
  return (
    <div className="paper-workspace" ref={workspace}>
      <nav className="workspace-nav" aria-label="Papers">
        <button type="button" className="secondary small" disabled={held || index === 0} onClick={() => go(index - 1)}>
          ← Previous
        </button>
        <label>
          <span className="hint">
            Paper {index + 1} of {rows.length}
          </span>
          <select aria-label="Paper" value={row.paper.id} disabled={held} onChange={(e) => setChosen(e.target.value)}>
            {rows.map((r) => (
              <option key={r.paper.id} value={r.paper.id}>
                {r.needsYou ? "● " : ""}
                {r.cells.some((c) => c.failed && !c.blind) ? "⚠ " : ""}
                {r.paper.title}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="secondary small" disabled={held || index === rows.length - 1} onClick={() => go(index + 1)}>
          Next →
        </button>
      </nav>
      {locked ? (
        <p className="hint">Save or cancel your edit to change paper.</p>
      ) : (
        noteHeld && <p className="hint">Save your note, or undo your changes to it, to change paper.</p>
      )}
      <div className="workspace-columns">
        <PaperList rows={rows} chosen={row.paper.id} held={held} onChoose={setChosen} />
        <PaperPanes
          key={row.paper.id}
          row={row}
          focus={question}
          onFocus={(q) => setFocus({ paper: row.paper.id, question: q })}
          onEditing={setLocked}
          onNote={setNoteHeld}
          {...actions}
        />
      </div>
    </div>
  );
}

/** The papers, each with what it waits for or who checked it. */
function PaperList({ rows, chosen, held, onChoose }: { rows: ReviewRow[]; chosen: string; held: boolean; onChoose: (id: string) => void }) {
  const { ref, pieces } = useVisibleRows(rows.length, { rowHeight: 62, keep: rows.findIndex((r) => r.paper.id === chosen) });
  // the paper in hand is in the list's view: when "Go to the next" chose one further down, and when
  // the list comes on screen (the chat was closed) after the drop-down chose one
  useEffect(() => {
    const list = ref.current;
    if (!list) return;
    const show = () => {
      const here = list.querySelector('[aria-current="true"]')?.getBoundingClientRect();
      const view = list.getBoundingClientRect();
      if (!here || view.height === 0) return;
      if (here.top < view.top) list.scrollTop -= view.top - here.top;
      else if (here.bottom > view.bottom) list.scrollTop += here.bottom - view.bottom;
    };
    show();
    if (typeof ResizeObserver === "undefined") return;
    let hidden = list.getBoundingClientRect().height === 0;
    const observer = new ResizeObserver(() => {
      const gone = list.getBoundingClientRect().height === 0;
      if (hidden && !gone) show(); // not at every size: the person may have scrolled the list
      hidden = gone;
    });
    observer.observe(list);
    return () => observer.disconnect();
  }, [chosen, ref]);
  return (
    <section className="paper-list" aria-label="Paper list">
      <p className="hint">
        {rows.some((r) => r.needsYou) && "Needs you first · "}
        {rows.length} {rows.length === 1 ? "paper" : "papers"}
      </p>
      <ul className="queue-list" ref={ref as RefObject<HTMLUListElement>}>
        {pieces.map((piece) => {
          if (!("row" in piece)) return <li key={piece.key} data-spacer="true" aria-hidden="true" style={{ height: piece.room, flex: "none" }} />;
          const { paper } = rows[piece.row];
          const state = paperState(rows[piece.row]);
          const here = paper.id === chosen;
          return (
            <li key={paper.id} aria-setsize={rows.length} aria-posinset={piece.row + 1}>
              <button
                type="button"
                className={`queue-row paper-state ${state.mark}${here ? " chosen" : ""}`}
                aria-current={here ? "true" : undefined}
                disabled={held && !here}
                onClick={() => onChoose(paper.id)}
              >
                <span className="queue-title">{paper.title}</span>
                <span className="queue-meta">
                  {paper.year && <span>{paper.year} ·</span>}
                  <span>{state.words}</span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

interface Editing {
  question: string;
  input: AnswerInput;
}

function PaperPanes({
  row,
  focus,
  onFocus: setFocus,
  onEditing,
  onNote,
  ...actions
}: { row: ReviewRow; focus: string; onFocus: (question: string) => void; onEditing: (open: boolean) => void; onNote: (unsaved: boolean) => void } & Actions) {
  const { slug, person, editable, named } = actions;
  const { paper, cells } = row;
  const [revealed, setRevealed] = useState<ReadonlySet<string>>(new Set());
  const [editing, setEditing] = useState<Editing | null>(null);
  // an edit closed by approval elsewhere is dropped, so a stage reopened in place starts clean
  const [wasEditable, setWasEditable] = useState(editable);
  if (editable !== wasEditable) {
    setWasEditable(editable);
    if (!editable) setEditing(null);
  }
  const open = editing !== null && editable; // approved elsewhere: nothing is left to save or cancel
  useEffect(() => {
    onEditing(open);
    return () => onEditing(false); // an edit does not outlive its paper
  }, [open, onEditing]);
  useEffect(() => () => onNote(false), [onNote]);
  /** What may be shown of an answer: nothing of a hidden one, not even to start an edit. */
  const shownAnswer = (cell: Cell) => (cell.blind && !revealed.has(cell.question.id) ? null : cell.answer);
  const focused = cells.find((c) => c.question.id === focus) ?? null;
  // an earlier answer to give again does not count until it is given again (#268)
  const checked = cells.filter((c) => c.answer?.source === "person" && !c.again).length;

  return (
    <div className="workspace-panes">
      <div className="workspace-paper">
        <PaperSource
          slug={slug}
          paper={paper}
          answer={focused ? shownAnswer(focused) : null}
          choice={focused?.question.id}
          canTake={editable}
          named={named}
          onTake={(text, page) => {
            const question = editing?.question ?? focus;
            const cell = cells.find((c) => c.question.id === question);
            if (!cell) return;
            const answer = shownAnswer(cell);
            const now = editing?.input.answer ?? (answer?.found ? answer.answer : "");
            setEditing({ question, input: { found: true, answer: now, quote: text, page } });
          }}
        />
      </div>
      <section className="workspace-answers" aria-label={`Answers for ${paper.title}`}>
        <header>
          <h3>{paper.title}</h3>
          <p className="queue-meta">
            {paper.year && <span>{paper.year}</span>}
            {paper.venue && <span>{paper.venue}</span>}
            {row.inSample && <span className="chip">Calibration</span>}
            {row.needsYou && <span className="chip warn">Needs your check</span>}
            <span>
              {checked} of {cells.length} checked
            </span>
          </p>
        </header>
        <ol className="paper-answers">
          {cells.map((cell) => (
            <AnswerRow
              key={cell.question.id}
              paper={paper.id}
              cell={cell}
              answer={shownAnswer(cell)}
              focused={cell.question.id === focus}
              editing={editing?.question === cell.question.id ? editing.input : null}
              locked={editing !== null && editing.question !== cell.question.id}
              onFocus={() => setFocus(cell.question.id)}
              onReveal={() => setRevealed((now) => new Set(now).add(cell.question.id))}
              onEdit={(input) => setEditing(input === null ? null : { question: cell.question.id, input })}
              {...actions}
            />
          ))}
        </ol>
        {/* a note can be written at any checkpoint (ProjectFlow.write_note), also after approval */}
        <Note slug={slug} paper={paper.id} person={person} editable={named} onUnsaved={onNote} />
      </section>
    </div>
  );
}

function AnswerRow({
  paper,
  cell,
  answer,
  focused,
  editing,
  locked,
  onFocus,
  onReveal,
  onEdit,
  editable,
  named,
  busy,
  onVerify,
  onSave,
}: {
  paper: string;
  cell: Cell;
  /** The answer as it may be shown: null while a calibration answer is hidden. */
  answer: AnswerFact | null;
  focused: boolean;
  editing: AnswerInput | null;
  /** Another answer is being edited. */
  locked: boolean;
  onFocus: () => void;
  onReveal: () => void;
  onEdit: (input: AnswerInput | null) => void;
} & Actions) {
  const { question } = cell;
  const hidden = cell.answer !== null && answer === null;
  const [error, setError] = useState<string | null>(null);
  const ref: CellRef = { paper, question: question.id };
  const can = named && !busy && !locked;

  async function run(work: () => Promise<string | null>) {
    setError(null);
    const failed = await work();
    setError(failed);
    if (failed === null) onEdit(null);
  }

  return (
    <li className={`paper-answer${cell.needsYou ? " needs" : ""}${focused ? " focused" : ""}`}>
      <button type="button" className="paper-question" aria-pressed={focused} onClick={onFocus}>
        <span className="crit-id">{question.id}</span> {question.text}
      </button>
      {hidden ? (
        <p className="quiet">
          {cell.again
            ? "Answer this again. The earlier answer was given under another version of the protocol, not on this calibration paper, so it is hidden and does not count toward the calibration until you give it here."
            : "The agent's answer is hidden until you answer: on a calibration paper your own answer is what the agent is measured against."}{" "}
          <button type="button" className="secondary small" onClick={onReveal}>
            {cell.again ? "Show the earlier answer" : "Show the agent's answer"}
          </button>
        </p>
      ) : answer === null ? (
        <p className="quiet">No answer yet.</p>
      ) : (
        <>
          <p className={`cell-answer${answer.found ? "" : " none"}`}>{answer.found ? answer.answer : "Not reported in the paper"}</p>
          {answer.found && answer.quote && (
            <blockquote className="quote">
              “{answer.quote}”<span className="hint"> p. {answer.page}</span>
            </blockquote>
          )}
          {answer.quote_check && FAILED.has(answer.quote_check) && <p className="hint">{CHECK_HELP[answer.quote_check]}</p>}
          <p className="cell-meta">
            {answer.quote_check && (
              <span className={`qc ${answer.quote_check}`} title={CHECK_HELP[answer.quote_check]}>
                {CHECK_WORDS[answer.quote_check]}
              </span>
            )}
            {answer.source === "agent" ? (
              <span className="hint">Suggested by the agent</span>
            ) : (
              <span className="checked">✓ Checked by {answer.verified_by ?? answer.by}</span>
            )}
          </p>
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {editing !== null && editable ? (
        <>
          <Correction
            question={question}
            value={editing}
            busy={busy}
            named={named}
            onChange={onEdit}
            onCancel={() => {
              setError(null);
              onEdit(null);
            }}
            onSave={() => void run(() => onSave(ref, editing))}
          />
          <p className="hint">Select a passage in the paper on the left to use it as the quote.</p>
        </>
      ) : (
        editable && (
          <div className="actions">
            {answer?.source === "agent" && (
              <button type="button" className="approve small" disabled={!can} onClick={() => void run(() => onVerify(ref))}>
                Accept
              </button>
            )}
            <button
              type="button"
              className="secondary small"
              disabled={!can}
              onClick={() => {
                onFocus();
                onEdit({
                  found: true,
                  answer: answer?.found ? answer.answer : "",
                  quote: answer?.quote ?? "",
                  page: answer?.page ?? null,
                });
              }}
            >
              {answer === null ? "Answer it yourself" : "Edit"}
            </button>
            <button
              type="button"
              className="secondary small"
              disabled={!can}
              onClick={() => void run(() => onSave(ref, { found: false, answer: "", quote: null, page: null }))}
            >
              Not reported
            </button>
          </div>
        )
      )}
    </li>
  );
}
