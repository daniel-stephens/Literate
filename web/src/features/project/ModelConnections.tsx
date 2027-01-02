// A person's own model connections (H13-6c): a button in the header of every page for a logged-in
// person opens a dialog listing them (GET /api/connections), to add, edit and delete one. The key
// field is write-only: the server answers only whether a key is set and, for a long key, its last
// four characters, and the field is emptied after each save. A refusal is shown in the server's words.
// Keyboard: focus moves into the dialog, Escape closes it, and focus goes back to the button.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, currentSession, type LlmCheck, type ModelConnection, type ModelConnectionIn, type ModelList, type ModelListIn } from "../../api";
import Dialog from "../../components/Dialog";
import { useLoad } from "../../data/useLoad";

export const KIND_NAMES: Record<ModelConnection["kind"], string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  "openai-compatible": "An OpenAI-compatible server",
};

/** What the list says about a connection's key: never the key itself. */
export function keyLabel(c: ModelConnection): string {
  if (!c.has_key) return "no key";
  return c.key_last4 ? `key ending ${c.key_last4}` : "key saved";
}

/** What the list says about a connection's prices. */
export function priceLabel(c: ModelConnection): string {
  if (c.price_in !== null && c.price_out !== null) {
    return `$${c.price_in} in, $${c.price_out} out per million tokens`;
  }
  return c.free ? "free (a model server of your organisation)" : "no prices: costs are not counted";
}

export default function ModelConnectionsButton() {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => {
    setOpen(false);
    button.current?.focus();
  }, []);
  return (
    <>
      <button ref={button} type="button" className="secondary" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        Model connections
      </button>
      {open && createPortal(<ConnectionsDialog onClose={close} />, document.body)}
    </>
  );
}

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof Error ? err.message : String(err);
}

function ConnectionsDialog({ onClose }: { onClose: () => void }) {
  const connections = useLoad("connections", () => api.connections());
  const list = connections.data;
  useEffect(() => {
    if (list) keepConnections(list); // the review's bar and pill show the same names and models (#1066)
  }, [list]);
  const load = connections.reload;
  const [failed, setFailed] = useState<string | null>(null); // a connection that could not be deleted
  const error = failed ?? connections.error;
  const [editing, setEditing] = useState<ModelConnection | "new" | null>(null);
  const [deleting, setDeleting] = useState<ModelConnection | null>(null);
  const [busy, setBusy] = useState(false);
  const tests = useSyncExternalStore(subscribeTests, readTests); // each connection's last test (#1043, #1061)
  const test = runTest;

  async function remove(c: ModelConnection) {
    setBusy(true);
    setFailed(null);
    try {
      await api.deleteConnection(c.id);
      setDeleting(null);
      load();
    } catch (err) {
      setFailed(message(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="Model connections" wide busy={busy} onClose={onClose}>
      <p className="hint">
        Your own connections to a model, with your own key. An owner of a review can run it on one of theirs, or check one
        against their screening first. Your key is kept encrypted and never shown again.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {editing ? (
        <ConnectionForm
          saved={editing === "new" ? null : editing}
          onDone={(stored) => {
            setEditing(null);
            load();
            void test(stored.id); // saved is not enough: say whether it answers
          }}
          onCancel={() => setEditing(null)}
        />
      ) : list === null ? (
        !error && <p role="status">Reading your connections…</p>
      ) : (
        <>
          {list.length === 0 ? (
            <p>You have no model connections yet.</p>
          ) : (
            <ul className="connection-list">
              {list.map((c) => (
                <li key={c.id}>
                  <div>
                    <strong>{c.name}</strong>: {KIND_NAMES[c.kind]} at <code>{c.host}</code>; {keyLabel(c)}; {priceLabel(c)}
                    <RowModel
                      connection={c}
                      onSaved={(stored) => {
                        load();
                        void test(stored.id); // the new model: is it there
                      }}
                    />
                    <TestResult tested={tests[c.id]} />
                  </div>
                  {deleting?.id === c.id ? (
                    <div className="connection-actions" role="group" aria-label={`Delete ${c.name}?`}>
                      <span>Delete it? A review that runs on it stops until its owner chooses another.</span>
                      <button type="button" disabled={busy} onClick={() => void remove(c)}>
                        Delete {c.name}
                      </button>
                      <button type="button" className="secondary" disabled={busy} onClick={() => setDeleting(null)}>
                        Keep it
                      </button>
                    </div>
                  ) : (
                    <div className="connection-actions">
                      <button
                        type="button"
                        className="secondary"
                        aria-label={`Test ${c.name}`}
                        disabled={tests[c.id]?.checking === true}
                        onClick={() => void test(c.id)}
                      >
                        {tests[c.id]?.checking ? "Testing…" : "Test"}
                      </button>
                      <button type="button" className="secondary" aria-label={`Edit ${c.name}`} onClick={() => setEditing(c)}>
                        Edit
                      </button>
                      <button type="button" className="secondary" aria-label={`Delete ${c.name}`} onClick={() => setDeleting(c)}>
                        Delete
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          <div className="modal-actions">
            <button type="button" onClick={() => setEditing("new")}>
              Add a connection
            </button>
            <span className="spacer" />
            <button type="button" className="secondary" onClick={onClose} disabled={busy}>
              Close
            </button>
          </div>
        </>
      )}
    </Dialog>
  );
}

/** The last test of each connection while the page is open (#1061), outside any dialog, so an
 * answer that arrives after the dialog closed is still shown when it opens again. */
let lastTests: Record<number, Tested> = {};
let testsSession = currentSession(); // the account the kept tests belong to
const NO_TESTS: Record<number, Tested> = {};
const testTickets: Record<number, number> = {}; // only a connection's newest test is shown
const testListeners = new Set<() => void>();

function subscribeTests(listener: () => void) {
  testListeners.add(listener);
  return () => {
    testListeners.delete(listener);
  };
}

function readTests() {
  return testsSession === currentSession() ? lastTests : NO_TESTS; // another account's are not shown
}

function keepTest(id: number, tested: Tested) {
  if (testsSession !== currentSession()) {
    testsSession = currentSession();
    lastTests = {};
  }
  lastTests = { ...lastTests, [id]: tested };
  testListeners.forEach((listener) => listener());
}

/** Ask the provider for its models with the connection's own key; spends no tokens. */
async function runTest(id: number): Promise<Tested> {
  const ticket = (testTickets[id] ?? 0) + 1;
  testTickets[id] = ticket;
  const mine = () => testTickets[id] === ticket; // a newer test (after an edit) wins
  const session = currentSession();
  keepTest(id, { checking: true });
  let done: Tested;
  try {
    done = { checking: false, check: await api.checkConnection(id) };
  } catch (err) {
    done = { checking: false, error: message(err) };
  }
  if (mine() && session === currentSession()) keepTest(id, done); // not into the next account's
  return done;
}

/** The caller's own connections, shared by every view of them on the page (the header's dialog,
 * the review's bar, dialog and pill), so a connection added or a model changed in one shows in
 * all (#1066). ``rows`` is null until read. */
interface Rows {
  rows: ModelConnection[] | null;
  error: string | null;
}
const NO_ROWS: Rows = { rows: null, error: null };
let rowsState: Rows = NO_ROWS;
let rowsSession = currentSession(); // the account the list belongs to (R2-1)
let readingIn: number | null = null; // the session a read under way was started in
let readAgain = false; // a connection was added during that read: read once more after it (R3-2)
const rowListeners = new Set<() => void>();

function setRows(next: Rows) {
  rowsState = next;
  rowsSession = currentSession();
  rowListeners.forEach((listener) => listener());
}

/** The list, if it is this account's; another account's is never shown. */
function readRows(): Rows {
  return rowsSession === currentSession() ? rowsState : NO_ROWS;
}

/** Read the caller's connections once, unless a read for this account is under way; with
 * ``added``, a read under way is followed by one more, as its answer may predate the add. */
function loadRows(added = false) {
  const session = currentSession();
  if (readingIn === session) {
    if (added) readAgain = true;
    return;
  }
  readingIn = session;
  readAgain = false;
  const after = () => {
    readingIn = null;
    if (readAgain) loadRows();
  };
  api.connections().then(
    (found) => {
      if (session !== currentSession()) return; // an answer for an earlier session
      keepConnections(Array.isArray(found) ? found : []);
      after();
    },
    (err: Error) => {
      if (session !== currentSession()) return;
      setRows({ rows: readRows().rows, error: err.message });
      after();
    },
  );
}

function subscribeRows(listener: () => void) {
  rowListeners.add(listener);
  return () => {
    rowListeners.delete(listener);
  };
}

/** Put the caller's connections, as just read, in the shared list. */
export function keepConnections(rows: ModelConnection[]) {
  setRows({ rows, error: null });
}

/** Put one connection just made or changed in the shared list; with the list not read yet (or
 * its read failed), read it whole instead of taking one for all (R2-2). */
export function keepConnection(row: ModelConnection) {
  const now = readRows().rows;
  if (now === null) {
    loadRows(true);
    return;
  }
  setRows({ rows: [...now.filter((c) => c.id !== row.id), row], error: null });
}

/** The caller's own connections, read once if ``enabled`` and not read yet. */
export function useSharedConnections(enabled: boolean): Rows {
  const state = useSyncExternalStore(subscribeRows, readRows);
  // a new session (a log-in again, a changed password) empties the list: read it again (R3-1)
  const session = currentSession();
  const unread = state.rows === null && state.error === null;
  useEffect(() => {
    if (enabled && unread) loadRows();
  }, [enabled, unread, session]);
  return state;
}

/** Forget the shared list (for tests). */
export function forgetConnections() {
  rowsState = NO_ROWS;
  readingIn = null;
  readAgain = false;
}

/** Test a saved connection of the caller's; its answer goes to every view of it (#1066). */
export const testConnection = runTest;

/** The last test of connection ``id``, started once if there is none and ``testable`` (the caller
 * owns it: only its owner may test it). The same answer shows wherever the connection is (#1066). */
export function useConnectionTest(id: number | null, testable: boolean): Tested | undefined {
  const tests = useSyncExternalStore(subscribeTests, readTests);
  const session = currentSession(); // a new session forgets the tests: test again (R3-1)
  useEffect(() => {
    if (id !== null && testable && !readTests()[id]) void runTest(id);
  }, [id, testable, session]);
  return id === null ? undefined : tests[id];
}

/** A test's colour, word and, when it is not green, why: for a status dot (#1066). */
export function testTone(tested: Tested | undefined): { tone: string; word: string; why: string | null } {
  if (!tested || tested.checking) return { tone: "checking", word: "Testing…", why: null };
  if (tested.error || !tested.check) return { tone: "off", word: "Test failed", why: `The test could not run: ${tested.error ?? "no answer"}` };
  const check = tested.check;
  if (!check.active) return { tone: "off", word: "Not connected", why: `Not connected: ${check.reason ?? "no answer"}` };
  if (check.model_listed === false) return { tone: "warn", word: "Connected, model not found", why: `The provider does not list ${check.model}` };
  if (check.tools === false) return { tone: "warn", word: "Connected, model cannot call tools", why: `${check.model} cannot call tools, which every Literate agent needs` };
  return { tone: "on", word: "Connected", why: null };
}

/** Forget the tests kept between openings of the dialog (for tests). */
export function forgetTests() {
  lastTests = {};
  for (const id of Object.keys(testTickets)) delete testTickets[Number(id)];
}

/** A saved connection's model as a list of the ones its key can use: choosing one saves it
 * (#1061). Without a list (no key, or the provider would not list them) the model is text. */
export function RowModel({ connection: c, onSaved }: { connection: ModelConnection; onSaved: (stored: ModelConnection) => void }) {
  const [models, setModels] = useState<string[] | null>(null);
  const [saving, setSaving] = useState(false);
  // the model chosen and the saved one it replaces: shown until the saved model changes (R1-5)
  const [chosen, setChosen] = useState<{ model: string; from: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const shown = chosen && chosen.from === c.model ? chosen.model : c.model;
  const listable = c.has_key || c.kind === "openai-compatible";
  useEffect(() => {
    if (!listable) return;
    let live = true;
    api
      .listModels({ kind: c.kind, base_url: c.base_url, connection_id: c.id })
      .then((answer) => {
        if (live && answer.active && answer.models.length > 0) setModels(answer.models);
      })
      .catch(() => {}); // the model stays as text; Edit still takes any name
    return () => {
      live = false;
    };
  }, [listable, c.kind, c.base_url, c.id]);

  async function choose(model: string) {
    setChosen({ model, from: c.model });
    setSaving(true);
    setError(null);
    try {
      const body: ModelConnectionIn = {
        name: c.name,
        kind: c.kind,
        model,
        base_url: c.base_url,
        price_in: c.price_in,
        price_out: c.price_out,
      }; // no api_key: the saved key is kept
      onSaved(await api.updateConnection(c.id, body));
    } catch (err) {
      setChosen(null); // not saved: back to the saved model
      setError(message(err));
    } finally {
      setSaving(false);
    }
  }

  if (!models)
    return (
      <div className="row-model">
        Model <strong>{c.model}</strong>
      </div>
    );
  const options = models.includes(shown) ? models : [shown, ...models];
  return (
    <div className="row-model">
      <label>
        Model{" "}
        <select aria-label={`Model for ${c.name}`} value={shown} disabled={saving} onChange={(e) => void choose(e.target.value)}>
          {options.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
      </label>
      {saving && <span className="hint"> Saving…</span>}
      {error && (
        <span className="error" role="alert">
          {" "}
          {error}
        </span>
      )}
    </div>
  );
}

/** A connection's last test: under way, its answer, or why it could not be asked. */
export interface Tested {
  checking: boolean;
  check?: LlmCheck;
  error?: string;
}

/** A connection's last test in words (#1043): connected and whether the model is listed, or why not. */
export function TestResult({ tested }: { tested: Tested | undefined }) {
  if (!tested) return null;
  const { checking, check, error } = tested;
  let text: string;
  let tone: string;
  if (checking) [text, tone] = ["Testing the connection…", "checking"];
  else if (error) [text, tone] = [`The test could not run: ${error}`, "off"];
  else if (!check) return null;
  else if (!check.active) [text, tone] = [`Not connected: ${check.reason ?? "no answer"}`, "off"];
  else if (check.model_listed === false) [text, tone] = [`Connected, but the provider does not list ${check.model}`, "warn"];
  else if (check.tools === false)
    [text, tone] = [`Connected, but ${check.model} cannot call tools, which every Literate agent needs`, "warn"];
  else [text, tone] = [`Connected in ${check.ms} ms${check.model ? `: ${check.model} is available` : ""}`, "on"];
  return (
    <div className={`llm-test ${tone}`} role="status">
      <span className="dot" aria-hidden="true" /> {text}
    </div>
  );
}

/** A price field's number, or null when it is empty. */
function price(text: string): number | null {
  return text.trim() === "" ? null : Number(text);
}

const TYPE_ANOTHER = "\u0000type";

/** The form that adds or edits a connection; ``onDone`` gets the connection as saved. Also used in
 * the review's LLM connection dialog, to add one where it is chosen (#1043). */
export function ConnectionForm({
  saved,
  onDone,
  onCancel,
  autoFocus = false,
}: {
  saved: ModelConnection | null;
  onDone: (stored: ModelConnection) => void;
  onCancel: () => void;
  /** Focus the name field when the form appears. */
  autoFocus?: boolean;
}) {
  const [name, setName] = useState(saved?.name ?? "");
  const [kind, setKind] = useState<ModelConnection["kind"]>(saved?.kind ?? "openai");
  const [model, setModel] = useState(saved?.model ?? "");
  const [baseUrl, setBaseUrl] = useState(saved?.base_url ?? "");
  const [key, setKey] = useState("");
  const [dropKey, setDropKey] = useState(false);
  const [priceIn, setPriceIn] = useState(saved?.price_in?.toString() ?? "");
  const [priceOut, setPriceOut] = useState(saved?.price_out?.toString() ?? "");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const compatible = kind === "openai-compatible";
  // the models the key can use (#1054): null until asked; ``typing`` keeps a free-text name
  const [models, setModels] = useState<string[] | null>(null);
  // a saved connection lists its models at once, a local one with no key too (#1055 R1-2)
  const opensListing = saved !== null && (saved.has_key || saved.kind === "openai-compatible");
  const [listing, setListing] = useState<string | null>(opensListing ? `Asking ${KIND_NAMES[kind]} for the models this key can use…` : null);
  const [typing, setTyping] = useState(false);
  const asked = useRef(0);
  const askedKey = useRef<string | null>(null);
  // what the person has typed in Model, and what it was when the provider was asked (#1055 R1-1)
  const modelNow = useRef(model);
  const modelAtAsk = useRef(model);
  const inputRef = useRef<HTMLInputElement>(null);
  const selectRef = useRef<HTMLSelectElement>(null);
  const focusNext = useRef<"input" | "select" | null>(null);

  function typeModel(value: string) {
    modelNow.current = value;
    setModel(value);
  }

  // a control swapped for another keeps the person's place: focus moves to the new one
  useEffect(() => {
    const target = focusNext.current === "select" ? selectRef.current : focusNext.current === "input" ? inputRef.current : null;
    if (target) {
      focusNext.current = null;
      target.focus();
    }
  });

  /** Show the provider's answer, unless a newer question was asked meanwhile. */
  const show = useCallback((ticket: number, answer: ModelList | Error) => {
    if (ticket !== asked.current) return;
    if (answer instanceof Error) {
      setModels(null);
      setListing(`Could not list the models: ${message(answer)}`);
      return;
    }
    if (answer.active && answer.models.length && document.activeElement === inputRef.current && inputRef.current !== null) {
      // the person is in the Model box: typing since the question keeps the box, else the list takes focus
      if (modelNow.current !== modelAtAsk.current) setTyping(true);
      else focusNext.current = "select";
    }
    setModels(answer.active ? answer.models : null);
    setListing(answer.active ? (answer.models.length ? null : "The provider lists no models: type one.") : `Could not list the models: ${answer.reason}`);
  }, []);

  function ask(body: ModelListIn) {
    const ticket = (asked.current += 1);
    modelAtAsk.current = modelNow.current;
    api.listModels(body).then(
      (answer) => show(ticket, answer),
      (err: unknown) => show(ticket, err instanceof Error ? err : new Error(String(err))),
    );
  }

  const savedKey = saved !== null && saved.kind === kind && !dropKey && (saved.has_key || kind === "openai-compatible");

  function loadModels(typedKey: string) {
    askedKey.current = typedKey;
    setListing(`Asking ${KIND_NAMES[kind]} for the models this key can use…`);
    ask({ kind, base_url: compatible ? baseUrl : null, api_key: typedKey || null, connection_id: !typedKey && savedKey ? saved.id : null });
  }

  // an edited connection lists its models at once; "Asking…" is the initial state
  useEffect(() => {
    if (!opensListing || saved === null) return;
    ask({ kind: saved.kind, base_url: saved.base_url, connection_id: saved.id });
    // only when the form opens on a saved connection
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** The list no longer holds for what was changed: drop it and any answer on its way (R1-3). */
  function forget() {
    asked.current += 1;
    askedKey.current = null;
    setModels(null);
    setListing(null);
    setTyping(false);
  }

  function changeKind(next: ModelConnection["kind"]) {
    forget(); // an answer for the old provider is dropped
    setKind(next);
  }

  const canList = compatible ? baseUrl.trim() !== "" : key.trim() !== "" || savedKey;
  const picking = models !== null && models.length > 0 && !typing;

  async function submit(event: FormEvent) {
    event.preventDefault();
    const body: ModelConnectionIn = {
      name,
      kind,
      model,
      base_url: compatible ? baseUrl : null,
      price_in: price(priceIn),
      price_out: price(priceOut),
    };
    if (key) body.api_key = key;
    else if (dropKey) body.api_key = "";
    setSaving(true);
    setError(null);
    try {
      const stored = await (saved ? api.updateConnection(saved.id, body) : api.addConnection(body));
      setKey("");
      onDone(stored);
    } catch (err) {
      setKey(""); // never kept in the page longer than one try
      setError(message(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="connection-form" onSubmit={(event) => void submit(event)} aria-label={saved ? `Edit ${saved.name}` : "A new connection"}>
      <label>
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required autoFocus={autoFocus} />
      </label>
      <label>
        <span>Provider</span>
        <select value={kind} onChange={(e) => changeKind(e.target.value as ModelConnection["kind"])}>
          {(Object.keys(KIND_NAMES) as ModelConnection["kind"][]).map((k) => (
            <option key={k} value={k}>
              {KIND_NAMES[k]}
            </option>
          ))}
        </select>
      </label>
      {compatible && (
        <label>
          <span>Server address</span>
          <input
            value={baseUrl}
            onChange={(e) => {
              setBaseUrl(e.target.value);
              forget();
            }}
            placeholder="https://models.example.org/v1"
            maxLength={300}
          />
        </label>
      )}
      <label>
        <span>API key{compatible ? " (if the server needs one)" : ""}</span>
        <input
          type="password"
          autoComplete="off"
          value={key}
          onChange={(e) => {
            setKey(e.target.value);
            forget();
          }}
          maxLength={500}
          placeholder={saved?.has_key ? `Saved (${keyLabel(saved)}): leave empty to keep it` : ""}
          onBlur={() => {
            // once per key, and only when the provider can be asked (R1-4)
            if (key.trim() && canList && askedKey.current !== key.trim()) loadModels(key.trim());
          }}
        />
      </label>
      {saved?.has_key && compatible && (
        <label className="inline">
          <input type="checkbox" checked={dropKey} disabled={key !== ""} onChange={(e) => setDropKey(e.target.checked)} /> Remove the
          saved key
        </label>
      )}
      <div className="connection-model">
        {picking ? (
          <label>
            <span>Model</span>
            <select
              value={model}
              required
              ref={selectRef}
              onChange={(e) => {
                if (e.target.value === TYPE_ANOTHER) {
                  setTyping(true);
                  focusNext.current = "input";
                } else typeModel(e.target.value);
              }}
            >
              {!model && (
                <option value="" disabled>
                  Choose a model
                </option>
              )}
              {model && !models.includes(model) && <option value={model}>{model} (not in the provider's list)</option>}
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
              <option value={TYPE_ANOTHER}>Type another model…</option>
            </select>
          </label>
        ) : (
          <label>
            <span>Model</span>
            <input ref={inputRef} value={model} onChange={(e) => typeModel(e.target.value)} maxLength={100} required />
          </label>
        )}
        <button
          type="button"
          className="secondary small"
          disabled={!canList}
          // keeps focus in the key box, so leaving it does not ask a second time (R1-4)
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => loadModels(key.trim())}
        >
          {models === null ? "Show the models" : "Refresh the list"}
        </button>
        {typing && models?.length ? (
          <button
            type="button"
            className="link"
            onClick={() => {
              setTyping(false);
              focusNext.current = "select";
            }}
          >
            Pick from the list
          </button>
        ) : null}
      </div>
      {listing && (
        <p className="hint" role="status">
          {listing}
        </p>
      )}
      <fieldset className="connection-prices">
        <legend>Prices, USD per million tokens (both, or neither)</legend>
        <label>
          <span>Input</span>
          <input type="number" min={0} step="any" value={priceIn} onChange={(e) => setPriceIn(e.target.value)} />
        </label>
        <label>
          <span>Output</span>
          <input type="number" min={0} step="any" value={priceOut} onChange={(e) => setPriceOut(e.target.value)} />
        </label>
      </fieldset>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="modal-actions">
        <span className="spacer" />
        <button type="button" className="secondary" onClick={onCancel} disabled={saving}>
          Cancel
        </button>
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : saved ? "Save" : "Add"}
        </button>
      </div>
    </form>
  );
}
