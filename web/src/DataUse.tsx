// "Where your papers go" (H12-4b): what this server sends to a model provider and to the
// databases, and where it keeps the files, from GET /api/data-use, which the server builds from its
// own config. The page is at /data-use, outside the app, so the log-in page can link to it; its
// content needs a login, and without one it says so and links back to the log-in page.
import { useEffect, useState } from "react";
import { api, ApiError, NOT_LOGGED_IN, type DataUse } from "./api";
import FeedbackButton from "./Feedback";
import { DATA_USE_PATH } from "./routes";

/** The link to this page, in the app's header and on the log-in page; with the open ``project``,
 * the page also names the hosts of the model connections that project uses (H13-6c). */
export function DataUseLink({ project }: { project?: string }) {
  const href = project ? `${DATA_USE_PATH}?project=${encodeURIComponent(project)}` : DATA_USE_PATH;
  return (
    <a className="data-use-link" href={href}>
      Where your papers go
    </a>
  );
}

const RUNTIME_NAMES: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  local: "A model server you run",
  claude_agent_sdk: "Anthropic, through the Claude Agent SDK",
  codex: "OpenAI, through the Codex CLI",
};

type State = { kind: "loading" } | { kind: "out" } | { kind: "error"; message: string } | { kind: "ready"; facts: DataUse };

export default function DataUsePage() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const project = new URLSearchParams(window.location.search).get("project") ?? undefined;
    api.dataUse(project).then(
      (facts) => setState({ kind: "ready", facts }),
      (e: unknown) =>
        setState(
          e instanceof ApiError && e.status === NOT_LOGGED_IN
            ? { kind: "out" }
            : { kind: "error", message: e instanceof Error ? e.message : String(e) },
        ),
    );
  }, []);

  return (
    <main className="data-use" aria-labelledby="data-use-title">
      <div className="back-row">
        <a href="/">Back to Literate</a> {state.kind === "ready" && <FeedbackButton project="" />}
      </div>
      <h1 id="data-use-title">Where your papers go</h1>
      {state.kind === "loading" && <p role="status">Reading this server's settings…</p>}
      {state.kind === "out" && (
        <p role="status">
          Log in to read this page: it describes this server's own settings. <a href="/">Log in</a>
        </p>
      )}
      {state.kind === "error" && (
        <p className="error" role="alert">
          {state.message}
        </p>
      )}
      {state.kind === "ready" && <Facts facts={state.facts} />}
    </main>
  );
}

function Facts({ facts }: { facts: DataUse }) {
  const { providers, stages, search, storage, policy } = facts;
  return (
    <>
      <section aria-labelledby="data-use-policy">
        <h2 id="data-use-policy">Your organisation's rules</h2>
        {policy.problem && (
          <p className="error" role="alert">
            {policy.problem}
          </p>
        )}
        <p className={policy.written ? "policy" : "policy missing"}>{policy.text}</p>
      </section>

      <section aria-labelledby="data-use-providers">
        <h2 id="data-use-providers">Model providers</h2>
        {providers.length === 0 ? (
          <p>No model provider is set up on this server: nothing is sent to one.</p>
        ) : null}
        {facts.billing && <p className="data-use-billing">{facts.billing}</p>}
        {providers.length === 0 ? null : (
          <ul>
            {providers.map((p, i) => (
              <li key={p.connection ? `connection:${p.connection}:${p.host}:${i}` : p.runtime}>
                <strong>{RUNTIME_NAMES[p.runtime] ?? p.runtime}</strong> at <code>{p.host}</code>
                {p.connection && <>, through the model connection “{p.connection}”</>}
                {p.on_this_server && " (on this server: nothing leaves it)"}
                {p.default && " (used unless a project picks another)"}
                {p.models.length > 0 && <>; models: {p.models.join(", ")}</>}
                {p.note && <>. Note: {p.note}.</>}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="data-use-stages">
        <h2 id="data-use-stages">What each stage sends to the model provider</h2>
        <dl>
          {stages.map((s) => (
            <div key={s.stage}>
              <dt>{s.stage}</dt>
              <dd>{s.sends}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section aria-labelledby="data-use-search">
        <h2 id="data-use-search">Searches</h2>
        {!search.enabled ? (
          <p>Searching is switched off on this server: no query is sent to any database.</p>
        ) : search.databases.length === 0 ? (
          <p>Searching is on, but no database can be reached from this server.</p>
        ) : (
          <>
            <p>
              A search sends its queries to these databases. Citation searching also sends OpenAlex and Semantic Scholar the identifiers
              (DOI, arXiv or database id) of the papers in the library, uploaded ones included, so these services
              can tell which papers are in the review. No paper's text is sent to them.
            </p>
            <p>The databases:</p>
            <ul>
              {search.databases.map((d) => (
                <li key={d.name}>
                  {d.name} at <code>{d.host}</code>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      <section aria-labelledby="data-use-storage">
        <h2 id="data-use-storage">Where files are kept</h2>
        <ul>
          <li>
            Uploaded files, on this server's disk at <code>{storage.files_dir}</code>.
          </li>
          <li>
            The review's records, in this server's database
            {storage.database_host && (
              <>
                {" "}
                at <code>{storage.database_host}</code>
              </>
            )}
            .
          </li>
          <li>
            {storage.backup_bucket ? (
              <>
                Nightly backups of both, in the S3 bucket <code>{storage.backup_bucket}</code>.
              </>
            ) : (
              "No S3 backup bucket is named in this server's settings."
            )}
          </li>
          <li>{facts.feedback}</li>
        </ul>
      </section>
    </>
  );
}
