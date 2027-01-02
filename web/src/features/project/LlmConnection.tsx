// The review's LLM connection: a status bar on the Project page (active or not, which provider and
// model, Test and Change) and a modal to change it, with a provider dropdown, the address of a
// local server, a model dropdown filled from what the provider lists, and Test connection. An owner
// can add a model connection of their own right there, and test the one chosen (#1043); on a server
// without models of its own only that part is shown.
// LlmPill is the same status, small, for the stage header. With a model connection named, the
// person's own is tested and named by its model; another owner's is not tested (#1066).
import { useEffect, useRef, useState } from "react";
import { api, type ApiError, type LlmCheck, type ModelConnection, type ReviewConfig, type ServerConfig } from "../../api";
import { loadServerConfig } from "../../data/serverConfig";
import Dialog from "../../components/Dialog";
import { checkNow, useLlmStatus } from "./llmStatus";
import { DEFAULTS, RUNTIME_LABEL, announceConfig, useReviewConfig } from "../../reviewConfig";
import { OWN_MODEL_NEEDED, OWNER_MUST_CHOOSE, useCanAct, type Role, cannot } from "../../access";
import { useServerModelsAnswer } from "../../data/useRunHeld";
import { ConnectionForm, RowModel, keepConnection, testConnection, testTone, useConnectionTest, useSharedConnections } from "./ModelConnections";

const LOCAL_EXAMPLES = "Ollama http://localhost:11434/v1 · LM Studio http://localhost:1234/v1 · vLLM http://localhost:8000/v1";
const NO_TOOLS =
  "this model cannot call tools, which every Literate agent needs; choose one that can (for example llama3.1, qwen2.5 or mistral-nemo)";

/** A named connection in words: by its name where the caller can see it, else by its number. */
function connectionLabel(id: number, mine: ModelConnection[]): string {
  const found = mine.find((c) => c.id === id);
  return found ? `${found.name} (${found.model})` : `connection ${id}, an owner's`;
}

/** The caller's own model connections, for an owner (empty for anyone else, or before they load);
 * ``loaded`` once they have been read, and ``add`` puts one just made into the list. The list is
 * shared with every other view of it on the page (#1066). */
function useMyConnections(owner: boolean): {
  mine: ModelConnection[];
  loaded: boolean;
  error: string | null;
  add: (made: ModelConnection) => void;
} {
  const { rows, error } = useSharedConnections(owner);
  return { mine: owner ? (rows ?? []) : [], loaded: rows !== null, error: owner ? error : null, add: keepConnection };
}

function describe(config: ReviewConfig, server: ServerConfig | null): string {
  const runtime = config.runtime ?? server?.default_runtime ?? null;
  const info = server?.runtimes.find((r) => r.name === runtime);
  const label = runtime ? (RUNTIME_LABEL[runtime] ?? runtime) : "Server default";
  const model = config.model ?? info?.default_model ?? null;
  const where = runtime === "local" ? (config.base_url ?? info?.base_url ?? null) : null;
  return [config.runtime ? label : `${label} (server default)`, model, where].filter(Boolean).join(" · ");
}

/** Whether the cost tracker prices ``model``: an exact id, or one with a snapshot date added. */
function isPriced(model: string, priced: { id: string }[]): boolean {
  const base = model.replace(/-\d{4}-\d{2}-\d{2}$/, "").replace(/-\d{8}$/, "");
  return priced.some((m) => m.id === model || m.id === base);
}

function stateOf(result: LlmCheck | null, checking: boolean, error: string | null = null): { tone: string; word: string } {
  if (checking) return { tone: "checking", word: "Checking…" };
  if (result === null) return error ? { tone: "off", word: "Check failed" } : { tone: "checking", word: "Checking…" };
  if (!result.active) return { tone: "off", word: "Not connected" };
  if (result.model_listed === false) return { tone: "warn", word: "Connected, model not found" };
  if (result.tools === false) return { tone: "warn", word: "Connected, model cannot call tools" };
  return { tone: "on", word: "Active" };
}

function useServerConfig(): ServerConfig | null {
  const [server, setServer] = useState<ServerConfig | null>(null);
  useEffect(() => {
    let current = true;
    loadServerConfig()
      .then((loaded) => {
        if (current && Array.isArray(loaded?.runtimes)) setServer(loaded);
      })
      .catch(() => {}); // the bar still shows the review's own choice
    return () => {
      current = false;
    };
  }, []);
  return server;
}

/** The small status for the stage header; clicking it opens the Project page. */
export function LlmPill({ slug, onOpen }: { slug: string; onOpen?: () => void }) {
  const { config } = useReviewConfig(slug);
  const models = useServerModelsAnswer();
  const ownOnly = models.serverModels === false; // the server runs no model of its own (#990)
  const named = config?.connection ?? null;
  const { mine, loaded, error: mineError } = useMyConnections(named !== null);
  const own = named !== null && mine.some((c) => c.id === named); // only its owner may test it
  const tested = useConnectionTest(named, own);
  // runs use the named connection, so the review's own provider and model are not tested (#615);
  // nor are they on a server without models of its own, which refuses the check: not before it says
  const { result, checking, error } = useLlmStatus(named === null && models.settled && !ownOnly ? config : null);
  if (named === null && ownOnly) {
    return (
      <button type="button" className="llm-pill off" onClick={onOpen} title="No model connection chosen" aria-label="LLM connection: no model connection chosen">
        <span className="dot" aria-hidden="true" />
        LLM · no model chosen
      </button>
    );
  }
  if (named !== null) {
    const chosen = mine.find((c) => c.id === named);
    const { tone, word, why } = own
      ? testTone(tested)
      : mineError
        ? { tone: "", word: "your connections cannot be read", why: mineError }
        : !loaded
          ? { tone: "", word: "reading your connections", why: null }
          : { tone: "", word: "not tested: an owner's connection", why: null };
    return (
      <button
        type="button"
        className={`llm-pill ${tone}`}
        onClick={onOpen}
        title={why ?? word}
        aria-label={`LLM connection: ${word}${chosen ? `, ${chosen.model}` : ""}`}
      >
        <span className="dot" aria-hidden="true" />
        LLM · {chosen ? chosen.model : "model connection"}
      </button>
    );
  }
  const { tone, word } = stateOf(result, checking, error);
  const model = result?.model ?? config?.model ?? null;
  return (
    <button
      type="button"
      className={`llm-pill ${tone}`}
      onClick={onOpen}
      title={result?.reason ?? error ?? word}
      aria-label={`LLM connection: ${word}${model ? `, ${model}` : ""}`}
    >
      <span className="dot" aria-hidden="true" />
      LLM{model ? ` · ${model}` : ""}
    </button>
  );
}

/** The status bar for the Project page, with the modal that changes the connection. */
export default function LlmConnection({ slug, person, role }: { slug: string; person: string; role?: Role }) {
  const { config, error: configError } = useReviewConfig(slug);
  const server = useServerConfig();
  const owner = role === "owner";
  const { mine, loaded, error: mineError, add } = useMyConnections(owner);
  const named = config?.connection ?? null;
  const models = useServerModelsAnswer();
  const ownOnly = models.serverModels === false; // the server runs no model of its own (#990)
  // the status check tests the review's runtime and model, which runs do not use while a connection
  // is named, and which a server without models of its own refuses to check: not before it says
  const { result, checking, error, recheck } = useLlmStatus(named === null && models.settled && !ownOnly ? config : null);
  const [open, setOpen] = useState(false);
  const chosen = named !== null ? (mine.find((c) => c.id === named) ?? null) : null; // the owner's own
  const tested = useConnectionTest(named, chosen !== null);
  if (configError) {
    return (
      <p className="error" role="alert">
        This review's LLM settings cannot be read: {configError}
      </p>
    );
  }
  const { tone, word, why } =
    named !== null
      ? chosen
        ? testTone(tested)
        : { tone: "", word: "", why: null }
      : { why: null, ...(ownOnly ? { tone: "off", word: "no model connection chosen" } : stateOf(result, checking, error))};
  return (
    <section className={`llm-bar ${tone}`} aria-label="LLM connection">
      <span className="dot" aria-hidden="true" />
      {named !== null ? (
        <div className="llm-bar-text">
          <strong>
            LLM connection: runs on model connection {connectionLabel(named, mine)}
            {chosen ? ` · ${word}` : ""}
          </strong>
          <span className="hint">
            {chosen
              ? (why ?? "Runs bill the key of this connection: the provider charges you.")
              : owner && mineError
                ? `Your connections cannot be read: ${mineError}`
                : owner && !loaded
                  ? "Reading your connections…"
                  : "Runs bill the key of this connection: the provider charges its owner. Only its owner can test it."}
          </span>
        </div>
      ) : ownOnly ? (
        <div className="llm-bar-text">
          <strong>LLM connection: {word}</strong>
          <span className="hint">{owner ? OWN_MODEL_NEEDED : OWNER_MUST_CHOOSE}</span>
        </div>
      ) : (
        <div className="llm-bar-text">
          <strong>LLM connection: {word}</strong>
          <span className="hint">
            {config ? describe(config, server) : "Loading…"}
            {result && !result.active && result.reason ? ` — ${result.reason}` : ""}
            {result?.active && result.model_listed === false ? ` — the provider does not list ${result.model}` : ""}
            {result?.active && result.tools === false ? ` — ${NO_TOOLS}` : ""}
            {error ? ` — ${error}` : ""}
          </span>
        </div>
      )}
      {chosen && (
        <button type="button" className="secondary small" disabled={tested?.checking === true} onClick={() => void testConnection(chosen.id)}>
          {tested?.checking ? "Testing…" : "Test"}
        </button>
      )}
      {named === null && !ownOnly && (
        <button type="button" className="secondary small" disabled={checking || config === null} onClick={recheck}>
          {checking ? "Testing…" : "Test"}
        </button>
      )}
      <button type="button" className="small" disabled={config === null} onClick={() => setOpen(true)}>
        Change…
      </button>
      {open && config && (
        <LlmModal
          slug={slug}
          person={person}
          config={config}
          server={server}
          owner={owner}
          mine={mine}
          loaded={loaded}
          mineError={mineError}
          onAdded={add}
          onClose={() => setOpen(false)}
        />
      )}
    </section>
  );
}

function LlmModal({
  slug,
  person,
  config,
  server,
  owner,
  mine,
  loaded,
  mineError,
  onAdded,
  onClose,
}: {
  slug: string;
  person: string;
  config: ReviewConfig;
  server: ServerConfig | null;
  /** Whether the caller owns the review: only an owner names or clears a connection. */
  owner: boolean;
  mine: ModelConnection[];
  /** Whether the owner's connections have been read (an empty list then means they have none). */
  loaded: boolean;
  mineError: string | null;
  /** A connection just added here, for the owner's list. */
  onAdded: (made: ModelConnection) => void;
  onClose: () => void;
}) {
  const [connection, setConnection] = useState<number | null>(config.connection ?? null);
  const chosenNow = useRef(connection); // the connection chosen now, for an answer that comes late
  useEffect(() => {
    chosenNow.current = connection;
  }, [connection]);
  const ownOnly = server?.server_models === false; // no provider of the server's own to choose (#990)
  const fixed = connection !== null || ownOnly; // the provider and model below are not used
  const [runtime, setRuntime] = useState(config.runtime ?? "");
  const [baseUrl, setBaseUrl] = useState(config.base_url ?? "");
  const [model, setModel] = useState(config.model ?? "");
  const [check, setCheck] = useState<LlmCheck | null>(null);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = useRef<HTMLSelectElement>(null);
  const latest = useRef(0); // only the newest test's answer is shown
  const asked = useRef(""); // the model the newest test asked about
  const named = useCanAct(person);
  // the new-connection form: until the person opens or closes it, open for an owner with none on a
  // server that runs only on people's own models
  const [addChoice, setAdding] = useState<boolean | null>(null);
  const adding = addChoice ?? (owner && ownOnly && loaded && mine.length === 0 && config.connection == null);
  const testable = connection !== null && mine.some((c) => c.id === connection); // the owner's own
  const wasAdding = useRef(adding);
  useEffect(() => {
    // the form's buttons are gone once it closes: focus the choice, so focus stays in the dialog
    if (wasAdding.current && !adding) first.current?.focus();
    wasAdding.current = adding;
  }, [adding]);

  useEffect(() => {
    first.current?.focus();
  }, []);

  const effective = runtime || server?.default_runtime || "";
  const info = server?.runtimes.find((r) => r.name === effective);
  const local = effective === "local";
  // a local server's own list; for a cloud provider the priced chat models (its list has embeddings,
  // image and audio models too)
  const listed = local ? (check?.active ? check.models : []) : (info?.models ?? []).map((m) => m.id);

  /** Drop the shown result or failure, and any test still running for the old provider or address. */
  function forget() {
    latest.current += 1;
    asked.current = "";
    setCheck(null);
    setTesting(false);
    setError(null); // a failed test was of the old provider or address too
  }

  /** Test the chosen model connection with its own key (#1043). */
  async function testChosen(id: number) {
    const ticket = ++latest.current;
    asked.current = "";
    setTesting(true);
    setError(null);
    try {
      // through the shared test, so the bar and the header pill show the same answer (#1066)
      const done = await testConnection(id);
      if (ticket === latest.current) {
        if (done.check) setCheck(done.check);
        else setError(done.error ?? "the test could not run");
      }
    } finally {
      if (ticket === latest.current) setTesting(false);
    }
  }

  /** Test ``chosen`` (default: the model field); a first local test also picks the first model. */
  async function test(chosen: string = model) {
    const ticket = ++latest.current;
    asked.current = chosen.trim();
    setTesting(true);
    setError(null);
    const address = local ? baseUrl.trim() || null : null;
    try {
      let result = await checkNow(runtime || null, chosen.trim() || null, address);
      if (ticket !== latest.current) return; // a newer test (another model) is under way
      if (result.active && !chosen && result.models.length > 0 && local) {
        setModel(result.models[0]);
        asked.current = result.models[0];
        result = await checkNow(runtime || null, result.models[0], address); // can it call tools?
        if (ticket !== latest.current) return;
      }
      setCheck(result);
    } catch (err) {
      if (ticket === latest.current) setError((err as Error).message);
    } finally {
      if (ticket === latest.current) setTesting(false);
    }
  }

  async function save() {
    setSaving(true);
    setError(null);
    const next: ReviewConfig = {
      ...DEFAULTS,
      ...config,
      runtime: runtime || null,
      model: model.trim() || null,
      base_url: local && runtime ? baseUrl.trim() || null : null,
      connection, // only an owner can change it; the server keeps one already named
    };
    try {
      const stored = await api.saveReviewConfig(slug, person.trim(), next);
      announceConfig(slug, stored);
      onClose();
    } catch (err) {
      setError((err as ApiError).message);
    } finally {
      setSaving(false);
    }
  }

  const runtimes = (server?.runtimes ?? []).filter((r) => r.name !== "fake" || config.runtime === "fake");
  const fields = !ownOnly; // on a server without models of its own only a model connection runs (#1043)
  return (
    <Dialog title="LLM connection" ownFocus onClose={onClose}>
      <p className="hint">
        {ownOnly ? (
          "Every agent in this review uses it. Runs bill the key of the model connection chosen."
        ) : (
          <>
            Every agent in this review uses it. API keys stay in the server&apos;s <code>.env</code>.
          </>
        )}
      </p>
      {owner && adding ? (
        <>
          <p className="hint">
            A connection to a model with your own key: OpenAI, Anthropic, or an OpenAI-compatible server (vLLM, Ollama
            and the like) at an address this server can reach. Your key is kept encrypted and never shown again.
          </p>
          <ConnectionForm
            saved={null}
            autoFocus
            onDone={(made) => {
              onAdded(made);
              setConnection(made.id);
              setAdding(false);
              forget();
              void testChosen(made.id);
            }}
            onCancel={() => setAdding(false)}
          />
        </>
      ) : (
        <>
          {owner ? (
            <div className="field">
              <label className="field">
                Model connection
                <select
                  ref={first}
                  aria-label="Model connection"
                  value={connection === null ? "" : String(connection)}
                  onChange={(e) => {
                    setConnection(e.target.value === "" ? null : Number(e.target.value));
                    forget();
                  }}
                >
                  <option value="">{ownOnly ? "None: the agent cannot run" : "None: the provider and model below"}</option>
                  {mine.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name} · {c.model} (yours)
                    </option>
                  ))}
                  {config.connection != null && !mine.some((c) => c.id === config.connection) && (
                    <option value={config.connection}>{connectionLabel(config.connection, mine)}</option>
                  )}
                </select>
                <span className="hint">
                  One of your own model connections, with your key.
                  {mineError ? ` Your connections cannot be read: ${mineError}` : ""}
                </span>
              </label>
              {connection !== null && mine.some((c) => c.id === connection) && (
                <RowModel
                  key={connection} // another connection's list and error never carry over (R1-1)
                  connection={mine.find((c) => c.id === connection)!}
                  onSaved={(stored) => {
                    onAdded(stored); // the list shows the new model
                    if (chosenNow.current === stored.id) void testChosen(stored.id);
                    else void testConnection(stored.id); // chosen no longer: not shown under another
                  }}
                />
              )}
              <button type="button" className="secondary small" onClick={() => setAdding(true)}>
                Add a connection…
              </button>
            </div>
          ) : (
            config.connection != null && (
              <p className="notice" role="status">
                This review runs on {connectionLabel(config.connection, mine)}. Only an owner can change or clear it.
              </p>
            )
          )}
          {ownOnly && connection === null && (
            <p className="notice" role="status">
              This server runs only on your own model.{" "}
              {owner ? "Add a connection with your own key, or choose one, to run the agent." : OWNER_MUST_CHOOSE}
            </p>
          )}
          {connection !== null && fields && (
            <p className="notice" role="status">
              Runs use the model connection {connectionLabel(connection, mine)}, not the provider and model below.
              {owner ? " Choose None above to use them." : ""}
            </p>
          )}
          {fields && (
            <>
              <label className="field">
                Provider
                <select
                  ref={owner ? undefined : first}
                  value={runtime}
                  disabled={fixed}
                  onChange={(e) => {
                    setRuntime(e.target.value);
                    setModel("");
                    forget();
                  }}
                >
                  <option value="">
                    Server default{server?.default_runtime ? `: ${RUNTIME_LABEL[server.default_runtime] ?? server.default_runtime}` : ""}
                  </option>
                  {runtimes.map((r) => (
                    <option key={r.name} value={r.name}>
                      {RUNTIME_LABEL[r.name] ?? r.name}
                      {r.ready ? "" : " (not available here)"}
                    </option>
                  ))}
                </select>
                {info && !info.ready && <span className="hint warn-text">{info.reason}</span>}
                {local && <span className="hint">Any server with an OpenAI-compatible API, running where Literate&apos;s server can reach it.</span>}
              </label>
              {local && runtime && (
                <label className="field">
                  Server address
                  <input
                    value={baseUrl}
                    disabled={fixed}
                    placeholder={info?.base_url ?? "http://localhost:11434/v1"}
                    onChange={(e) => {
                      setBaseUrl(e.target.value);
                      forget();
                    }}
                  />
                  <span className="hint">{LOCAL_EXAMPLES}</span>
                </label>
              )}
              <label className="field">
                Model
                <input
                  aria-label="Model"
                  list="llm-model-options"
                  value={model}
                  disabled={fixed}
                  placeholder={info?.default_model ?? (local ? "Type a model name, or test to list the server's models" : "the provider's default")}
                  onChange={(e) => {
                    const next = e.target.value;
                    // a suggestion picked arrives without a typing kind (or as a replacement); keystrokes
                    // say insertText / deleteContentBackward, and are tested on leaving the field instead
                    const kind = (e.nativeEvent as InputEvent).inputType;
                    const picked = listed.includes(next) && (!kind || kind === "insertReplacementText");
                    setModel(next);
                    if (local && picked) void test(next);
                  }}
                  onBlur={() => {
                    const typed = model.trim();
                    if (local && typed && typed !== asked.current) void test(typed); // typed by hand
                  }}
                />
                <datalist id="llm-model-options">
                  {listed.map((id) => (
                    <option key={id} value={id} />
                  ))}
                </datalist>
                <span className="hint">
                  Type any model name{listed.length > 0 ? ", or pick one of the suggestions" : ""}.
                  {info?.default_model ? ` Empty means ${info.default_model}.` : ""}
                </span>
                {!local && model.trim() && (info?.models?.length ?? 0) > 0 && !isPriced(model.trim(), info?.models ?? []) && (
                  <span className="hint warn-text">
                    This model has no price in the cost tracker, so it is charged at the most expensive rate
                    {server?.fallback_price ? ` ($${server.fallback_price.input_usd} in / $${server.fallback_price.output_usd} out per 1M tokens)` : ""}.
                  </span>
                )}
                {local && <span className="hint">A local model costs nothing; its tokens are still counted.</span>}
              </label>
            </>
          )}
          <div className={`llm-test ${check ? stateOf(check, false).tone : ""}`} role="status">
            {check === null ? (
              fixed ? null : <span className="hint">Test the connection before saving.</span>
            ) : check.active ? (
              <span>
                <span className="dot" aria-hidden="true" /> Connected in {check.ms} ms · {check.models.length} models listed
                {check.model_listed === false ? ` · ${check.model} is not one of them` : ""}
                {check.tools === false && <span className="warn-text"> · {NO_TOOLS}</span>}
              </span>
            ) : (
              <span>
                <span className="dot" aria-hidden="true" /> Not connected: {check.reason}
              </span>
            )}
          </div>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {!named && <p className="hint">{cannot("change the connection")}</p>}
          <div className="modal-actions">
            {(fields || testable) && (
              <button
                type="button"
                className="secondary"
                disabled={testing || (fixed && !testable)}
                onClick={() => void (testable && connection !== null ? testChosen(connection) : test())}
              >
                {testing ? "Testing…" : "Test connection"}
              </button>
            )}
            <span className="spacer" />
            <button type="button" className="secondary" onClick={onClose}>
              Cancel
            </button>
            <button
              type="button"
              disabled={!named || saving || (!owner && connection !== null) || (connection === null && local && !!runtime && !model.trim())}
              onClick={() => void save()}
            >
              Save
            </button>
          </div>
        </>
      )}
    </Dialog>
  );
}
