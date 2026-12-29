import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { api, onLoggedOut } from "./api";
import { subscribe } from "./events";
import { FakeEventSource } from "./setupTests";
import SignIn, { RETRY_MS } from "./SignIn";

const DANA = { username: "dana", admin: false };

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  document.cookie = "csrftoken=token-1";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A server with one account (dana / the right password), a session flag and the CSRF check. */
function server(
  options: {
    logout?: [number, unknown];
    hold?: Map<string, Promise<void>>;
    limited?: string;
    account?: { username: string; admin: boolean };
  } = {},
) {
  const account = options.account ?? DANA;
  let loggedIn = false;
  const calls: { method: string; path: string; csrf: string | null }[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = url.replace(/^\/api/, "");
    const csrf = new Headers(init?.headers).get("X-CSRFToken");
    calls.push({ method, path, csrf });
    const held = options.hold?.get(path);
    const wasLoggedIn = loggedIn; // a held request is answered for the session it was sent in
    if (held) await held;
    const answer = (code: number, data: unknown) => new Response(JSON.stringify(data), { status: code });
    if (method !== "GET" && csrf !== "token-1") return answer(403, { detail: "CSRF" });
    if (path === "/auth/me") return (held ? wasLoggedIn : loggedIn) ? answer(200, account) : answer(401, { detail: "Not logged in" });
    if (path === "/auth/login" && options.limited) return answer(429, { detail: options.limited });
    if (path === "/auth/login") {
      const body = JSON.parse(String(init?.body)) as { username: string; password: string };
      if (body.username !== "dana" || body.password !== "right password") {
        return answer(401, { detail: "Wrong username or password" });
      }
      loggedIn = true;
      return answer(200, account);
    }
    if (!(held ? wasLoggedIn : loggedIn)) return answer(401, { detail: "Not logged in" });
    if (path === "/auth/logout" && options.logout) return answer(...options.logout);
    if (path === "/auth/logout") {
      loggedIn = false;
      return answer(200, {});
    }
    if (path === "/projects" && method === "POST") return answer(201, {});
    if (path.startsWith("/projects/demo/files/")) return answer(200, {});
    if (path === "/projects") return answer(200, { projects: [] });
    return answer(404, { detail: "not in this test" });
  });
  vi.stubGlobal("fetch", fetchMock);
  return {
    calls,
    end: () => {
      loggedIn = false;
    },
  };
}

function deferred(): { promise: Promise<void>; release: () => void } {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

async function logIn() {
  await userEvent.type(await screen.findByLabelText("Username"), "dana");
  await userEvent.type(screen.getByLabelText("Password"), "right password{Enter}");
  await screen.findByRole("button", { name: "Log out" });
}

function renderApp() {
  render(<SignIn>{(session) => <App session={session} />}</SignIn>);
}

describe("SignIn", () => {
  it("shows the log-in page when nobody is logged in, with labelled fields", async () => {
    server();
    renderApp();
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Username")).toHaveFocus());
    expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
    expect(screen.queryByRole("button", { name: "Log out" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Your name")).not.toBeInTheDocument();
  });

  it("announces a wrong password and clears it", async () => {
    server();
    renderApp();
    await userEvent.type(await screen.findByLabelText("Username"), "dana");
    await userEvent.type(screen.getByLabelText("Password"), "wrong{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password");
    expect(screen.getByLabelText("Password")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Log out" })).not.toBeInTheDocument();
  });

  it("shows the server's message when there were too many failed log-ins (429), even for the right password", async () => {
    const message = "Too many failed log-ins: try again in 10 minutes.";
    server({ limited: message });
    renderApp();
    await userEvent.type(await screen.findByLabelText("Username"), "dana");
    await userEvent.type(screen.getByLabelText("Password"), "right password{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("button", { name: "Log in" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Log out" })).not.toBeInTheDocument();
  });

  it("logs in with the CSRF token, shows the app with a log-out button, and logs out", async () => {
    const { calls } = server();
    renderApp();
    await userEvent.type(await screen.findByLabelText("Username"), "dana");
    await userEvent.type(screen.getByLabelText("Password"), "right password");
    await userEvent.click(screen.getByRole("button", { name: "Log in" }));
    expect(await screen.findByRole("button", { name: "Log out" })).toBeInTheDocument();
    expect(screen.getByText("dana", { selector: "strong" })).toBeInTheDocument();
    expect(screen.queryByLabelText("Your name")).not.toBeInTheDocument(); // the account is the person (H12-3)
    expect(calls.find((c) => c.path === "/auth/login")?.csrf).toBe("token-1");

    await userEvent.click(screen.getByRole("button", { name: "Log out" }));
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/auth/logout")?.csrf).toBe("token-1");
  });

  it("links to the admin page in the header for an admin only", async () => {
    server();
    renderApp();
    await logIn();
    expect(screen.queryByRole("link", { name: "Admin" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Log out" }));

    server({ account: { username: "dana", admin: true } });
    await logIn();
    expect(screen.getByRole("link", { name: "Admin" })).toHaveAttribute("href", "/admin/");
  });

  it("goes back to the log-in page when the session ends (a 401 from any route)", async () => {
    const { end } = server();
    renderApp();
    await userEvent.type(await screen.findByLabelText("Username"), "dana");
    await userEvent.type(screen.getByLabelText("Password"), "right password{Enter}");
    await screen.findByRole("button", { name: "Log out" });
    end();
    await api.listProjects().catch(() => undefined);
    await waitFor(() => expect(screen.getByRole("form", { name: "Log in" })).toBeInTheDocument());
  });

  it("asks who is logged in once, even with React's double effects (so no stale CSRF cookie)", async () => {
    const { calls } = server();
    render(
      <StrictMode>
        <SignIn>{(session) => <App session={session} />}</SignIn>
      </StrictMode>,
    );
    await screen.findByRole("form", { name: "Log in" });
    expect(calls.filter((c) => c.path === "/auth/me")).toHaveLength(1);
  });

  it("says when the server cannot be reached, and tries again", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    renderApp();
    expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the Literate server");
    server();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
  });

  it("shows the log-in page by itself once the server answers, asking again with a growing pause (#1015)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const down = vi.fn(async () => Promise.reject(new TypeError("Failed to fetch")));
      vi.stubGlobal("fetch", down);
      renderApp();
      expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the Literate server. It may be restarting");
      expect(screen.getByRole("alert")).not.toHaveTextContent("make");
      expect(screen.getByText("This page also tries again by itself.")).toBeInTheDocument();
      const asked = () => down.mock.calls.length;
      const first = asked();
      await vi.advanceTimersByTimeAsync(RETRY_MS[0]);
      await waitFor(() => expect(asked()).toBe(first + 1));
      await vi.advanceTimersByTimeAsync(RETRY_MS[1] - 100);
      expect(asked()).toBe(first + 1); // the second pause is longer
      server(); // the server is back
      await vi.advanceTimersByTimeAsync(200);
      expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not ask while the tab is hidden, and asks at once when it is shown (#1015)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let visibility: DocumentVisibilityState = "visible";
    const spy = vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
    try {
      const down = vi.fn(async () => Promise.reject(new TypeError("Failed to fetch")));
      vi.stubGlobal("fetch", down);
      renderApp();
      await screen.findByRole("alert");
      visibility = "hidden";
      document.dispatchEvent(new Event("visibilitychange"));
      const before = down.mock.calls.length;
      await vi.advanceTimersByTimeAsync(RETRY_MS[RETRY_MS.length - 1] * 2);
      expect(down.mock.calls.length).toBe(before); // hidden: nothing asked
      server();
      visibility = "visible";
      document.dispatchEvent(new Event("visibilitychange"));
      expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    } finally {
      spy.mockRestore();
      vi.useRealTimers();
    }
  });

  it("asks again after a proxy's 502 with no body, but not after a 500 with the server's reason (#1018 R1-1)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let proxy = true;
      const answer = vi.fn(async () =>
        proxy ? new Response("Bad Gateway", { status: 502 }) : new Response(JSON.stringify({ detail: "The server cannot write its files" }), { status: 500 }),
      );
      vi.stubGlobal("fetch", answer);
      renderApp();
      expect(await screen.findByRole("alert")).toHaveTextContent("Can't reach the Literate server");
      expect(screen.getByText("This page also tries again by itself.")).toBeInTheDocument();
      cleanup();
      proxy = false;
      renderApp();
      expect(await screen.findByRole("alert")).toHaveTextContent("The server cannot write its files");
      expect(screen.queryByText("This page also tries again by itself.")).not.toBeInTheDocument();
      const before = answer.mock.calls.length;
      await vi.advanceTimersByTimeAsync(RETRY_MS[0] * 3);
      expect(answer.mock.calls.length).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it("waits for Try again after an error that is not about reaching the server (#1015)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const refused = vi.fn(async () => new Response(JSON.stringify({ detail: "Forbidden: bad origin" }), { status: 403 }));
      vi.stubGlobal("fetch", refused);
      renderApp();
      expect(await screen.findByRole("alert")).toHaveTextContent("Forbidden: bad origin");
      expect(screen.queryByText("This page also tries again by itself.")).not.toBeInTheDocument();
      const before = refused.mock.calls.length;
      await vi.advanceTimersByTimeAsync(RETRY_MS[0] * 3);
      expect(refused.mock.calls.length).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it("announces a failed log-out and keeps the app: the person is still logged in", async () => {
    server({ logout: [500, { detail: "the database cannot be reached" }] });
    renderApp();
    await logIn();
    await userEvent.click(screen.getByRole("button", { name: "Log out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not log out: the database cannot be reached. You are still logged in.",
    );
    expect(screen.getByRole("button", { name: "Log out" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Log in" })).not.toBeInTheDocument();
  });

  it("counts a 401 to log-out as logged out", async () => {
    server({ logout: [401, { detail: "Not logged in" }] });
    renderApp();
    await logIn();
    await userEvent.click(screen.getByRole("button", { name: "Log out" }));
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
  });

  it("tells the log-in page when the event stream is refused (EventSource hides the 401)", async () => {
    const { end } = server();
    renderApp();
    await logIn();
    const told = vi.fn();
    const stop = onLoggedOut(told);
    const unsubscribe = subscribe("demo", () => {});
    end();
    FakeEventSource.fail();
    await waitFor(() => expect(told).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole("form", { name: "Log in" })).toBeInTheDocument());
    unsubscribe();
    stop();
  });

  it("does not cover a new log-in with a 401 to a request sent before it", async () => {
    const slow = deferred();
    const { end } = server({ hold: new Map([["/projects/slow", slow.promise]]) });
    renderApp();
    await logIn();
    end();
    const stale = api.status("slow").catch(() => undefined); // sent in the ended session
    await api.listProjects().catch(() => undefined); // the session has ended: the form
    await logIn();
    slow.release();
    await stale;
    expect(screen.getByRole("button", { name: "Log out" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Log in" })).not.toBeInTheDocument();
  });

  it("ignores an answer about who is logged in that was asked before the session ended", async () => {
    const slow = deferred();
    server({ hold: new Map([["/auth/me", slow.promise]]) });
    renderApp(); // its /auth/me waits
    await api.listProjects().catch(() => undefined); // a 401 while it waits: the form
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    slow.release();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getByRole("form", { name: "Log in" })).toBeInTheDocument();
  });

  it("sends the CSRF token on a JSON write and on an upload", async () => {
    const { calls } = server();
    renderApp();
    await logIn();
    await api.createProject("demo", "Demo", "scoping");
    await api.upload("demo", new File(["%PDF"], "a.pdf", { type: "application/pdf" }), "dana");
    expect(calls.find((c) => c.method === "POST" && c.path === "/projects")?.csrf).toBe("token-1");
    expect(calls.find((c) => c.method === "PUT" && c.path.startsWith("/projects/demo/files/"))?.csrf).toBe("token-1");
  });

  it("keeps unsaved text when the same account logs back in", async () => {
    const { end } = server();
    renderApp();
    await logIn();
    await userEvent.type(screen.getByLabelText("Review title"), "Half-typed title");
    end();
    await api.listProjects().catch(() => undefined);
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    expect(screen.getByText("Your session ended. Log in again to go on where you were.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Review title" })).not.toBeInTheDocument(); // hidden, inert
    await logIn();
    expect(screen.getByLabelText("Review title")).toHaveValue("Half-typed title");
  });
});
