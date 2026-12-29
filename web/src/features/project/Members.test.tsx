import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import Members from "./Members";
import { forgetServerConfig } from "../../data/serverConfig";
import type { Role } from "../../access";

type Row = { username: string; role: Role };
type Call = { method: string; path: string; body: unknown };

/** A server with ``rows`` as the members, ``mine`` as the caller's role and ``users`` as accounts. */
function server(rows: Row[], mine: Role, users: string[] = [], refuse?: { status: number; detail: string }) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, path, body });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "/projects/demo/members") return json({ members: rows, role: mine });
      if (method === "GET" && path === "/users") return json({ users });
      if (refuse) return json({ detail: refuse.detail }, refuse.status);
      const name = decodeURIComponent(path.split("/").pop() ?? "");
      if (method === "PUT") {
        rows = [...rows.filter((r) => r.username !== name), { username: name, role: (body as { role: Role }).role }];
        return json({ username: name, role: (body as { role: Role }).role });
      }
      if (method === "DELETE") {
        rows = rows.filter((r) => r.username !== name);
        return json({ removed: name });
      }
      return json({ detail: `unexpected ${method} ${path}` }, 404);
    }),
  );
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("Members", () => {
  it("says whose key a run bills on a server without models of its own, and only there (#990)", async () => {
    server([{ username: "dana", role: "owner" }], "owner");
    const members = vi.mocked(fetch).getMockImplementation()!;
    let serverModels = false;
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url) === "/api/config"
        ? new Response(JSON.stringify({ runtimes: [], connectors: [], problems: [], server_models: serverModels }), { status: 200 })
        : members(url, init),
    );
    const line = /it bills the key of the model connection an owner chose/;
    const { unmount } = render(<Members slug="demo" />);
    expect(await screen.findByText(line)).toBeInTheDocument();
    unmount();
    forgetServerConfig();
    serverModels = true;
    render(<Members slug="demo" />);
    expect(await screen.findByText("dana")).toBeInTheDocument();
    await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/config", expect.anything()));
    expect(screen.queryByText(line)).not.toBeInTheDocument();
  });

  it("keeps the members list when the account list fails to load", async () => {
    server([{ username: "dana", role: "owner" }], "owner");
    const fetched = globalThis.fetch as unknown as (url: string, init?: RequestInit) => Promise<Response>;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) =>
        url === "/api/users" ? new Response(JSON.stringify({ detail: "users down" }), { status: 500 }) : fetched(url, init),
      ),
    );
    render(<Members slug="demo" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("users down");
    expect(within(screen.getByRole("table")).getByText("dana")).toBeInTheDocument();
  });

  it("lets an owner add a person, who is then listed", async () => {
    const calls = server([{ username: "dana", role: "owner" }], "owner", ["ana", "dana"]);
    render(<Members slug="demo" />);
    const table = await screen.findByRole("table");
    expect(within(table).getByText("dana")).toBeInTheDocument();
    const person = screen.getByLabelText("Person");
    expect(within(person).queryByRole("option", { name: "dana" })).not.toBeInTheDocument(); // already on it
    await within(person).findByRole("option", { name: "ana" }); // the accounts load after the list
    await userEvent.selectOptions(person, "ana");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "read-only");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await within(table).findByText("ana")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "PUT")).toEqual({
      method: "PUT",
      path: "/projects/demo/members/ana",
      body: { role: "read-only" },
    });
    expect(screen.getByLabelText("Role of ana")).toHaveValue("read-only");
  });

  it("lets an owner change a role and remove a person (Remove by keyboard)", async () => {
    const calls = server(
      [
        { username: "ana", role: "reviewer" },
        { username: "dana", role: "owner" },
      ],
      "owner",
    );
    render(<Members slug="demo" />);
    const role = await screen.findByLabelText("Role of ana");
    role.focus();
    await userEvent.selectOptions(role, "owner");
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && (c.body as Row).role === "owner")).toBe(true));
    const remove = screen.getByRole("button", { name: "Remove ana" });
    remove.focus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(screen.queryByText("ana")).not.toBeInTheDocument());
    expect(calls.some((c) => c.method === "DELETE" && c.path === "/projects/demo/members/ana")).toBe(true);
  });

  it("shows the server's refusal in an alert", async () => {
    const detail = "A project needs at least one owner";
    server([{ username: "dana", role: "owner" }], "owner", [], { status: 409, detail });
    render(<Members slug="demo" />);
    await userEvent.click(await screen.findByRole("button", { name: "Remove dana" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    expect(screen.getByText("dana")).toBeInTheDocument();
  });

  it.each(["read-only", "reviewer"] as const)("shows a %s member the list with no edit controls", async (mine) => {
    const calls = server(
      [
        { username: "dana", role: "owner" },
        { username: "rita", role: mine },
      ],
      mine,
    );
    render(<Members slug="demo" />);
    const table = await screen.findByRole("table");
    expect(within(table).getByText("rita")).toBeInTheDocument();
    expect(within(table).getByText("Owner")).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByText(/Only the review's owners/)).toBeInTheDocument();
    expect(calls.some((c) => c.path === "/users")).toBe(false); // the picker is not loaded
  });
});
