import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { api } from "./api";
import SignIn from "./SignIn";

const DANA = { username: "dana", admin: false };

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
  document.cookie = "csrftoken=token-1";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A server with one account (dana / the right password), a session flag and the CSRF check. */
function server() {
  let loggedIn = false;
  const calls: { method: string; path: string; csrf: string | null }[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const path = url.replace(/^\/api/, "");
    const csrf = new Headers(init?.headers).get("X-CSRFToken");
    calls.push({ method, path, csrf });
    const answer = (code: number, data: unknown) => new Response(JSON.stringify(data), { status: code });
    if (method !== "GET" && csrf !== "token-1") return answer(403, { detail: "CSRF" });
    if (path === "/auth/me") return loggedIn ? answer(200, DANA) : answer(401, { detail: "Not logged in" });
    if (path === "/auth/login") {
      const body = JSON.parse(String(init?.body)) as { username: string; password: string };
      if (body.username !== "dana" || body.password !== "right password") {
        return answer(401, { detail: "Wrong username or password" });
      }
      loggedIn = true;
      return answer(200, DANA);
    }
    if (!loggedIn) return answer(401, { detail: "Not logged in" });
    if (path === "/auth/logout") {
      loggedIn = false;
      return answer(200, {});
    }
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

function renderApp() {
  render(<SignIn>{(session) => <App session={session} />}</SignIn>);
}

describe("SignIn", () => {
  it("shows the log-in page when nobody is logged in, with labelled fields", async () => {
    server();
    renderApp();
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    expect(screen.getByLabelText("Username")).toHaveFocus();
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

  it("logs in with the CSRF token, shows the app with a log-out button, and logs out", async () => {
    const { calls } = server();
    renderApp();
    await userEvent.type(await screen.findByLabelText("Username"), "dana");
    await userEvent.type(screen.getByLabelText("Password"), "right password");
    await userEvent.click(screen.getByRole("button", { name: "Log in" }));
    expect(await screen.findByRole("button", { name: "Log out" })).toBeInTheDocument();
    expect(screen.getByText("dana")).toBeInTheDocument();
    expect(screen.getByLabelText("Your name")).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/auth/login")?.csrf).toBe("token-1");

    await userEvent.click(screen.getByRole("button", { name: "Log out" }));
    expect(await screen.findByRole("form", { name: "Log in" })).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/auth/logout")?.csrf).toBe("token-1");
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
});
