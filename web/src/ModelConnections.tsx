// A person's own model connections (H13-6c): a button in the header of every page for a logged-in
// person opens a dialog listing them (GET /api/connections), to add, edit and delete one. The key
// field is write-only: the server answers only whether a key is set and, for a long key, its last
// four characters, and the field is emptied after each save. A refusal is shown in the server's words.
// Keyboard: focus moves into the dialog, Escape closes it, and focus goes back to the button.
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, type ModelConnection, type ModelConnectionIn } from "./api";
import { useLoad } from "./data/useLoad";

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
  const load = connections.reload;
  const [failed, setFailed] = useState<string | null>(null); // a connection that could not be deleted
  const error = failed ?? connections.error;
  const [editing, setEditing] = useState<ModelConnection | "new" | null>(null);
  const [deleting, setDeleting] = useState<ModelConnection | null>(null);
  const [busy, setBusy] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const pressedOutside = useRef(false);

  useEffect(() => {
    heading.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, busy]);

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
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        pressedOutside.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (pressedOutside.current && event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        className="modal wide"
        role="dialog"
        aria-modal="true"
        data-keys="own"
        aria-labelledby="connections-title"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id="connections-title" ref={heading} tabIndex={-1}>
          Model connections
        </h2>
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
            onDone={() => {
              setEditing(null);
              load();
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
                      <strong>{c.name}</strong>: {KIND_NAMES[c.kind]} at <code>{c.host}</code>, model {c.model}; {keyLabel(c)};{" "}
                      {priceLabel(c)}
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
      </div>
    </div>
  );
}

/** A price field's number, or null when it is empty. */
function price(text: string): number | null {
  return text.trim() === "" ? null : Number(text);
}

function ConnectionForm({
  saved,
  onDone,
  onCancel,
}: {
  saved: ModelConnection | null;
  onDone: () => void;
  onCancel: () => void;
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
      await (saved ? api.updateConnection(saved.id, body) : api.addConnection(body));
      setKey("");
      onDone();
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
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required />
      </label>
      <label>
        <span>Provider</span>
        <select value={kind} onChange={(e) => setKind(e.target.value as ModelConnection["kind"])}>
          {(Object.keys(KIND_NAMES) as ModelConnection["kind"][]).map((k) => (
            <option key={k} value={k}>
              {KIND_NAMES[k]}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span>Model</span>
        <input value={model} onChange={(e) => setModel(e.target.value)} maxLength={100} required />
      </label>
      {compatible && (
        <label>
          <span>Server address</span>
          <input
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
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
          onChange={(e) => setKey(e.target.value)}
          maxLength={500}
          placeholder={saved?.has_key ? `Saved (${keyLabel(saved)}): leave empty to keep it` : ""}
        />
      </label>
      {saved?.has_key && compatible && (
        <label className="inline">
          <input type="checkbox" checked={dropKey} disabled={key !== ""} onChange={(e) => setDropKey(e.target.checked)} /> Remove the
          saved key
        </label>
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
