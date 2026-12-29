// Logins (H12-1): the app is shown only to a logged-in person. Without a session the server
// answers 401 on every route but health and log-in, and this shows the log-in page instead; any
// later 401 (the session expired, or someone logged out in another tab) brings the page back.
// There is no sign-up: an admin creates accounts on the server (README, "Accounts").
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError, OFFLINE, onLoggedOut, type Account } from "./api";
import { DataUseLink } from "./DataUse";

/** What the app gets once someone is logged in. */
export interface Session {
  account: Account;
  logOut: () => void;
}

type State =
  | { kind: "checking" }
  | { kind: "out"; kept: Account | null }
  | { kind: "in"; account: Account }
  | { kind: "error"; message: string; offline: boolean };

/** One `GET /auth/me` at a time: React's development double effects (and any other caller) share
 * it, so two answers never race to set the CSRF cookie, an older token overwriting the one log-in
 * gave. */
let asking: Promise<Account> | null = null;
/** Bumped by logging in or out: an answer to an older question must not undo it. */
let generation = 0;

/** The pauses before asking again while the server cannot be reached (#1015), the last one repeated:
 * a server restarting for an update is back within seconds, one that is down for longer is not
 * asked every second. */
export const RETRY_MS = [1000, 2000, 4000, 8000, 15000, 30000];

function whoIsLoggedIn(): Promise<Account> {
  asking ??= api.me().finally(() => {
    asking = null;
  });
  return asking;
}

export default function SignIn({ children }: { children: (session: Session) => ReactNode }) {
  const [state, setState] = useState<State>({ kind: "checking" });
  const [logOutError, setLogOutError] = useState<string | null>(null);

  // who is logged in; the state changes only once the server answers
  const load = useCallback(() => {
    const asked = generation;
    const settle = (next: State) => {
      if (asked === generation) setState(next);
    };
    whoIsLoggedIn()
      .then((account) => settle({ kind: "in", account }))
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 401) settle({ kind: "out", kept: null });
        else {
          // no answer at all, or a 5xx without a body (a proxy's during a restart): `api.ts` says
          // OFFLINE for exactly these. A 5xx with the server's own reason waits for Try again.
          const offline = e instanceof ApiError && e.message === OFFLINE;
          settle({ kind: "error", message: e instanceof Error ? e.message : String(e), offline });
        }
      });
  }, []);

  useEffect(load, [load]);
  const check = useCallback(() => {
    setState({ kind: "checking" });
    load();
  }, [load]);

  // while the server cannot be reached, ask again by itself with a growing pause, and not while the
  // tab is hidden: it asks again when it is shown (#1015). Try again still asks at once.
  const retries = useRef(0);
  const waiting = state.kind === "error" && state.offline ? state : null;
  useEffect(() => {
    if (waiting === null) {
      retries.current = 0;
      return;
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    const hidden = () => document.visibilityState === "hidden";
    if (!hidden()) {
      timer = setTimeout(load, RETRY_MS[Math.min(retries.current, RETRY_MS.length - 1)]);
      retries.current += 1;
    }
    const shown = () => {
      clearTimeout(timer);
      if (!hidden()) load(); // shown again: ask now; a failure schedules the next pause
    };
    document.addEventListener("visibilitychange", shown);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", shown);
    };
  }, [waiting, load]);
  useEffect(
    () =>
      // the session ended under the app (expired, or logged out in another tab): the form covers
      // the app, which stays mounted, hidden and inert, so unsaved text survives logging back in
      onLoggedOut(() => {
        generation += 1;
        setState((now) =>
          now.kind === "in" ? { kind: "out", kept: now.account } : now.kind === "out" ? now : { kind: "out", kept: null },
        );
      }),
    [],
  );

  const loggedIn = useCallback((account: Account) => {
    generation += 1;
    setLogOutError(null);
    setState({ kind: "in", account });
  }, []);

  const logOut = useCallback(() => {
    setLogOutError(null);
    api.logout().then(
      () => {
        generation += 1;
        setState({ kind: "out", kept: null });
      },
      (e: unknown) => {
        if (e instanceof ApiError && e.status === 401) {
          generation += 1; // no session any more: logged out all the same
          setState({ kind: "out", kept: null });
        } else {
          setLogOutError(`Could not log out: ${e instanceof Error ? e.message : String(e)}. You are still logged in.`);
        }
      },
    );
  }, []);

  const kept = state.kind === "in" ? state.account : state.kind === "out" ? state.kept : null;
  const shown = state.kind === "in";
  return (
    <>
      {!shown && (
        <main className="sign-in">
          <h1>
            <span className="logo" aria-hidden="true">
              L
            </span>
            Literate
          </h1>
          {state.kind === "checking" && <p role="status">Checking your session…</p>}
          {state.kind === "error" && (
            <>
              <p className="error" role="alert">
                {state.message}
              </p>
              {state.offline && <p className="quiet">This page also tries again by itself.</p>}
              <button type="button" onClick={check}>
                Try again
              </button>
            </>
          )}
          {state.kind === "out" && (
            <LogInForm
              note={kept ? "Your session ended. Log in again to go on where you were." : null}
              onLoggedIn={loggedIn}
            />
          )}
        </main>
      )}
      {logOutError && shown && (
        <p className="error banner" role="alert">
          {logOutError}
        </p>
      )}
      {kept && (
        // the same account logging back in finds the app as it was; another account gets a new one
        <div key={kept.username} className="session" hidden={!shown} inert={!shown}>
          {children({ account: kept, logOut })}
        </div>
      )}
    </>
  );
}

function LogInForm({ note, onLoggedIn }: { note: string | null; onLoggedIn: (account: Account) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = useRef<HTMLInputElement>(null);

  useEffect(() => first.current?.focus(), []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await whoIsLoggedIn().catch(() => undefined); // sets the CSRF cookie the log-in needs
      onLoggedIn(await api.login(username.trim(), password));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <form className="sign-in-form" aria-labelledby="sign-in-title" onSubmit={submit}>
      <h2 id="sign-in-title">Log in</h2>
      {note && <p role="status">{note}</p>}
      <label>
        Username
        <input
          ref={first}
          name="username"
          autoComplete="username"
          required
          value={username}
          onChange={(e) => setUsername(e.target.value)}
        />
      </label>
      <label>
        Password
        <input
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <button type="submit" disabled={busy}>
        {busy ? "Logging in…" : "Log in"}
      </button>
      <p className="hint">No account? Ask the person who runs this server to create one.</p>
      <p className="hint">
        <DataUseLink />
      </p>
    </form>
  );
}
