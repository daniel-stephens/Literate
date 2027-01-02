import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../App";
import type { LlmCheck, ModelConnection } from "../../api";
import ModelConnectionsButton, { forgetConnections, forgetTests } from "./ModelConnections";
import type { Session } from "../../SignIn";

const KEY = "sk-own-key-not-real-7f3a9c2e1b";

const LAB: ModelConnection = {
  id: 1,
  name: "Lab OpenAI",
  kind: "openai",
  model: "gpt-4.1",
  base_url: null,
  host: "api.openai.com",
  has_key: true,
  key_last4: "2e1b",
  price_in: 2,
  price_out: 8,
  free: false,
};

/** The connections tested (their check URLs), and what the provider answers a test (#1043). */
let checked: string[] = [];
/** What each model-list request sent, and the provider's list (#1054). */
let listed: Record<string, unknown>[] = [];
/** When set, the model list waits for it before answering (a slow provider, #1055 R1-1). */
let hold: Promise<void> | null = null;
let catalogue: { active: boolean; reason: string | null; models: string[] } = { active: true, reason: null, models: ["gpt-4.1", "gpt-4.1-mini"] };
let provider: LlmCheck = { runtime: "openai", active: true, reason: null, model: "gpt-4.1", model_listed: true, models: ["gpt-4.1"], base_url: null, ms: 85, tools: null };

/** A server keeping a person's connections; it refuses an openai-compatible one without an
 * address, as the real one does. Returns the bodies written and the methods used. */
function serve(start: ModelConnection[] = []) {
  let rows = [...start];
  const writes: { method: string; url: string; body: Record<string, unknown> | null }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const reply = (code: number, body: unknown) => new Response(code === 204 ? null : JSON.stringify(body), { status: code });
      const method = init?.method ?? "GET";
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
      if (url === "/api/projects") return reply(200, { projects: [] });
      if (!url.startsWith("/api/connections")) return reply(404, { detail: "not in this test" });
      if (method === "GET") return reply(200, rows);
      if (url === "/api/connections/models") {
        listed.push(body ?? {});
        if (hold) await hold;
        return reply(200, catalogue);
      }
      if (url.endsWith("/check")) {
        checked.push(url);
        return reply(200, provider);
      }
      writes.push({ method, url, body });
      const id = Number(url.split("/").pop());
      if (method === "DELETE") {
        rows = rows.filter((r) => r.id !== id);
        return reply(204, null);
      }
      if (body?.kind === "openai-compatible" && !body.base_url) {
        return reply(422, { detail: "An OpenAI-compatible connection needs its server's address" });
      }
      const key = typeof body?.api_key === "string" ? body.api_key : undefined;
      const old = rows.find((r) => r.id === id);
      const row: ModelConnection = {
        ...LAB,
        id: old?.id ?? rows.length + 10,
        name: String(body?.name),
        kind: body?.kind as ModelConnection["kind"],
        model: String(body?.model),
        has_key: key === undefined ? (old?.has_key ?? false) : key !== "",
        key_last4: key === undefined ? (old?.key_last4 ?? null) : key ? key.slice(-4) : null,
        price_in: (body?.price_in as number | null) ?? null,
        price_out: (body?.price_out as number | null) ?? null,
      };
      rows = [...rows.filter((r) => r.id !== row.id), row];
      return reply(method === "POST" ? 201 : 200, row);
    }),
  );
  return writes;
}

async function openDialog() {
  await userEvent.click(screen.getByRole("button", { name: "Model connections" }));
  return screen.findByRole("dialog", { name: "Model connections" });
}

const CONNECTED = provider;

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  checked = [];
  provider = CONNECTED;
  listed = [];
  hold = null;
  catalogue = { active: true, reason: null, models: ["gpt-4.1", "gpt-4.1-mini"] };
  forgetTests();
  forgetConnections();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Model connections", () => {
  it("is a button in the header for a logged-in person", () => {
    serve();
    const session: Session = { account: { username: "dana", admin: false }, logOut: () => {} };
    render(<App session={session} />);
    expect(within(screen.getAllByRole("banner")[0]).getByRole("button", { name: "Model connections" })).toBeInTheDocument();
  });

  it("adds a connection; the key is sent once and never shown back", async () => {
    const writes = serve();
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    expect(dialog).toHaveAttribute("data-keys", "own");
    expect(await within(dialog).findByText("You have no model connections yet.")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
    await userEvent.type(within(dialog).getByLabelText("Name"), "Lab OpenAI");
    await userEvent.type(within(dialog).getByLabelText("Model"), "gpt-4.1");
    const key = within(dialog).getByLabelText("API key");
    expect(key).toHaveAttribute("type", "password");
    await userEvent.type(key, KEY);
    await userEvent.type(within(dialog).getByLabelText("Input"), "2");
    await userEvent.type(within(dialog).getByLabelText("Output"), "8");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add" }));
    expect(await within(dialog).findByText("Lab OpenAI")).toBeInTheDocument();
    expect(writes).toEqual([
      {
        method: "POST",
        url: "/api/connections",
        body: { name: "Lab OpenAI", kind: "openai", model: "gpt-4.1", base_url: null, api_key: KEY, price_in: 2, price_out: 8 },
      },
    ]);
    expect(dialog).toHaveTextContent("key ending 2e1b");
    expect(dialog).toHaveTextContent("$2 in, $8 out per million tokens");
    expect(dialog.textContent).not.toContain(KEY);
  });

  it("edits a connection and keeps the saved key unless a new one is typed", async () => {
    const writes = serve([LAB]);
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Edit Lab OpenAI" }));
    const key = within(dialog).getByLabelText("API key");
    expect(key).toHaveValue("");
    expect(key).toHaveAttribute("placeholder", "Saved (key ending 2e1b): leave empty to keep it");
    // its saved key lists the models at once: the model is a pick (#1054)
    const model = await within(dialog).findByRole("combobox", { name: "Model" });
    const asked = { kind: "openai", base_url: null, connection_id: 1 };
    expect(listed).toEqual([asked, asked]); // the row's list (#1061), then the form's
    await userEvent.selectOptions(model, "gpt-4.1-mini");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await within(dialog).findByText(/gpt-4.1-mini/);
    expect(writes[0].method).toBe("PUT");
    expect(writes[0].url).toBe("/api/connections/1");
    expect(writes[0].body).not.toHaveProperty("api_key");
    expect(writes[0].body).toMatchObject({ model: "gpt-4.1-mini", price_in: 2, price_out: 8 });
  });

  it("removes the saved key of an openai-compatible connection when the box is ticked", async () => {
    const gateway: ModelConnection = { ...LAB, id: 2, name: "Gateway", kind: "openai-compatible", base_url: "https://gw.example.org/v1" };
    const writes = serve([gateway]);
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Edit Gateway" }));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /Remove the saved key/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveLength(1));
    expect(writes[0].method).toBe("PUT");
    expect(writes[0].url).toBe("/api/connections/2");
    expect(writes[0].body).toMatchObject({ api_key: "" });
  });

  it("shows a refusal in words and clears the key typed", async () => {
    serve();
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Add a connection" }));
    await userEvent.type(within(dialog).getByLabelText("Name"), "GPU");
    await userEvent.selectOptions(within(dialog).getByLabelText("Provider"), "openai-compatible");
    await userEvent.type(within(dialog).getByLabelText("Model"), "llama3.1");
    await userEvent.type(within(dialog).getByLabelText("API key (if the server needs one)"), "local-token");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("An OpenAI-compatible connection needs its server's address");
    expect(within(dialog).getByLabelText("API key (if the server needs one)")).toHaveValue("");
    expect(within(dialog).getByLabelText("Server address")).toBeInTheDocument();
  });

  it("shows a delete the server refuses, in its words, and keeps the connection listed (H14-2b)", async () => {
    serve([LAB]);
    const served = globalThis.fetch;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) =>
        init?.method === "DELETE"
          ? new Response(JSON.stringify({ detail: "A review is running on this connection" }), { status: 409 })
          : served(url, init),
      ),
    );
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Delete Lab OpenAI" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete Lab OpenAI" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("A review is running on this connection");
    expect(within(dialog).getByText("Lab OpenAI")).toBeInTheDocument();
  });

  it("deletes a connection after asking, and closes on Escape with focus back on the button", async () => {
    const writes = serve([LAB]);
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Delete Lab OpenAI" }));
    expect(within(dialog).getByRole("group", { name: "Delete Lab OpenAI?" })).toHaveTextContent("A review that runs on it stops");
    expect(writes).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete Lab OpenAI" }));
    expect(await within(dialog).findByText("You have no model connections yet.")).toBeInTheDocument();
    expect(writes).toEqual([{ method: "DELETE", url: "/api/connections/1", body: null }]);
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Model connections" })).toHaveFocus();
  });

  it("tests a connection as soon as it is added: saving alone is not enough (#1043)", async () => {
    serve();
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Add a connection" }));
    await userEvent.type(within(dialog).getByLabelText("Name"), "Lab OpenAI");
    await userEvent.type(within(dialog).getByLabelText("Model"), "gpt-4.1");
    await userEvent.type(within(dialog).getByLabelText("API key"), KEY);
    await userEvent.click(within(dialog).getByRole("button", { name: "Add" }));
    expect(await within(dialog).findByText(/Connected in 85 ms: gpt-4.1 is available/)).toBeInTheDocument();
    expect(checked).toEqual(["/api/connections/10/check"]);
  });

  it("tests a saved connection on request and says why it is not connected (#1043)", async () => {
    serve([LAB]);
    provider = { ...provider, active: false, reason: "the provider refused the key (HTTP 401)", model_listed: null, models: [] };
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Test Lab OpenAI" }));
    expect(await within(dialog).findByText("Not connected: the provider refused the key (HTTP 401)")).toBeInTheDocument();
    expect(checked).toEqual(["/api/connections/1/check"]);
  });

  it("shows only the newest test when an older one answers late (#1044 R1-4)", async () => {
    serve([LAB]);
    const served = vi.mocked(fetch).getMockImplementation()!;
    let releaseFirst: () => void = () => {};
    const first = new Promise<void>((resolve) => (releaseFirst = resolve));
    let calls = 0;
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      if (String(url).endsWith("/check") && (calls += 1) === 1) {
        await first; // the first test is slow, and fails
        return new Response(JSON.stringify({ ...provider, active: false, reason: "timed out" }), { status: 200 });
      }
      return served(url, init);
    });
    render(<ModelConnectionsButton />);
    const dialog = await openDialog();
    await userEvent.click(await within(dialog).findByRole("button", { name: "Test Lab OpenAI" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Edit Lab OpenAI" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText(/Connected in 85 ms/)).toBeInTheDocument();
    releaseFirst();
    await new Promise((r) => setTimeout(r, 20));
    expect(within(dialog).queryByText(/timed out/)).toBeNull();
    expect(within(dialog).getByText(/Connected in 85 ms/)).toBeInTheDocument();
  });

  describe("the models a key can use (#1054)", () => {
    it("lists them once a key is typed, as a dropdown, and saves the pick", async () => {
      const writes = serve();
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
      await userEvent.type(within(dialog).getByLabelText("Name"), "Lab OpenAI");
      expect(within(dialog).getByRole("button", { name: "Show the models" })).toBeDisabled(); // no key yet
      await userEvent.type(within(dialog).getByLabelText("API key"), KEY);
      await userEvent.tab(); // leaving the key asks the provider
      const model = await within(dialog).findByRole("combobox", { name: "Model" });
      expect(listed).toEqual([{ kind: "openai", base_url: null, api_key: KEY, connection_id: null }]);
      expect(within(model).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose a model", "gpt-4.1", "gpt-4.1-mini", "Type another model…"]);
      await userEvent.selectOptions(model, "gpt-4.1-mini");
      await userEvent.click(within(dialog).getByRole("button", { name: "Add" }));
      await within(dialog).findByText("Lab OpenAI");
      expect(writes[0].body).toMatchObject({ model: "gpt-4.1-mini", api_key: KEY });
      expect(dialog.textContent).not.toContain(KEY);
    });

    it("keeps a saved model the list does not hold, and still takes a typed name", async () => {
      const writes = serve([{ ...LAB, model: "ft:gpt-4.1:lab" }]);
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(await within(dialog).findByRole("button", { name: "Edit Lab OpenAI" }));
      const model = await within(dialog).findByRole("combobox", { name: "Model" });
      expect(model).toHaveValue("ft:gpt-4.1:lab");
      expect(within(model).getByRole("option", { name: "ft:gpt-4.1:lab (not in the provider's list)" })).toBeInTheDocument();
      await userEvent.selectOptions(model, "Type another model…");
      const typed = within(dialog).getByRole("textbox", { name: "Model" });
      await userEvent.clear(typed);
      await userEvent.type(typed, "gpt-5-preview");
      await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      await within(dialog).findByText(/gpt-5-preview/);
      expect(writes[0].body).toMatchObject({ model: "gpt-5-preview" });
    });

    it("says why the models could not be listed and leaves the name to type", async () => {
      catalogue = { active: false, reason: "the provider refused the key (HTTP 401)", models: [] };
      serve();
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
      await userEvent.selectOptions(within(dialog).getByLabelText("Provider"), "anthropic");
      await userEvent.type(within(dialog).getByLabelText("API key"), KEY);
      await userEvent.click(within(dialog).getByRole("button", { name: "Show the models" }));
      expect(await within(dialog).findByText("Could not list the models: the provider refused the key (HTTP 401)")).toBeInTheDocument();
      expect(within(dialog).getByRole("textbox", { name: "Model" })).toBeInTheDocument();
      expect(listed[0]).toMatchObject({ kind: "anthropic" });
    });

    it("keeps the Model box and what is typed in it when the list arrives late (#1055 R1-1)", async () => {
      let release = () => {};
      hold = new Promise<void>((done) => (release = done));
      serve();
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
      await userEvent.type(within(dialog).getByLabelText("API key"), KEY);
      await userEvent.tab(); // to Model; the provider is asked
      const box = within(dialog).getByRole("textbox", { name: "Model" });
      expect(box).toHaveFocus();
      await userEvent.type(box, "gpt-4.1-m");
      release();
      expect(await within(dialog).findByRole("button", { name: "Pick from the list" })).toBeInTheDocument();
      const still = within(dialog).getByRole("textbox", { name: "Model" });
      expect(still).toHaveValue("gpt-4.1-m");
      expect(still).toHaveFocus();
      await userEvent.type(still, "ini");
      expect(still).toHaveValue("gpt-4.1-mini");
    });

    it("moves focus to the list when it arrives while Model is empty", async () => {
      let release = () => {};
      hold = new Promise<void>((done) => (release = done));
      serve();
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
      await userEvent.type(within(dialog).getByLabelText("API key"), KEY);
      await userEvent.tab();
      release();
      const list = await within(dialog).findByRole("combobox", { name: "Model" });
      await waitFor(() => expect(list).toHaveFocus());
      await userEvent.selectOptions(list, "Type another model…");
      await waitFor(() => expect(within(dialog).getByRole("textbox", { name: "Model" })).toHaveFocus());
    });

    it("lists a saved OpenAI-compatible connection's models at its address (#1055 R1-2)", async () => {
      const gateway: ModelConnection = { ...LAB, id: 4, name: "Gateway", kind: "openai-compatible", base_url: "https://gw.example.org/v1", host: "gw.example.org" };
      serve([gateway]);
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(await within(dialog).findByRole("button", { name: "Edit Gateway" }));
      await within(dialog).findByRole("combobox", { name: "Model" });
      const asked = { kind: "openai-compatible", base_url: "https://gw.example.org/v1", connection_id: 4 };
      expect(listed).toEqual([asked, asked]); // the row's list (#1061), then the form's
    });

    it("drops the list when the address or key changes, asks once per key, and not without an address (R1-3, R1-4)", async () => {
      serve();
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(within(dialog).getByRole("button", { name: "Add a connection" }));
      await userEvent.selectOptions(within(dialog).getByLabelText("Provider"), "openai-compatible");
      await userEvent.type(within(dialog).getByLabelText(/API key/), KEY);
      await userEvent.tab();
      expect(listed).toEqual([]); // no address yet: nothing to ask
      await userEvent.type(within(dialog).getByLabelText("Server address"), "https://a.example.org/v1");
      await userEvent.click(within(dialog).getByRole("button", { name: "Show the models" }));
      await within(dialog).findByRole("combobox", { name: "Model" });
      await userEvent.type(within(dialog).getByLabelText("Server address"), "x");
      expect(within(dialog).queryByRole("combobox", { name: "Model" })).toBeNull(); // server A's list is gone
      await userEvent.click(within(dialog).getByLabelText(/API key/));
      await userEvent.tab(); // a new address: asked again
      await waitFor(() => expect(listed).toHaveLength(2));
      await userEvent.click(within(dialog).getByLabelText(/API key/));
      await userEvent.tab(); // the same key and address: not asked a third time
      expect(listed).toHaveLength(2);
    });

    it("asks with no saved key once its removal is ticked (#1055 R1-7)", async () => {
      const gateway: ModelConnection = { ...LAB, id: 5, name: "Gateway", kind: "openai-compatible", base_url: "https://gw.example.org/v1", host: "gw.example.org" };
      serve([gateway]);
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await userEvent.click(await within(dialog).findByRole("button", { name: "Edit Gateway" }));
      await within(dialog).findByRole("combobox", { name: "Model" });
      await userEvent.click(within(dialog).getByLabelText(/Remove the\s+saved key/));
      await userEvent.click(within(dialog).getByRole("button", { name: "Refresh the list" }));
      await waitFor(() => expect(listed).toHaveLength(3)); // the row's, the form's, the refresh
      expect(listed[2]).toMatchObject({ connection_id: null });
    });
  });

  describe("the model in a connection's row (#1061)", () => {
    it("changes the model from the row, keeping the key, and tests the new one", async () => {
      const writes = serve([LAB]);
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      const pick = await within(dialog).findByRole("combobox", { name: "Model for Lab OpenAI" });
      await userEvent.selectOptions(pick, "gpt-4.1-mini");
      await waitFor(() => expect(checked).toEqual(["/api/connections/1/check"]));
      // the whole connection is sent again, with only the model changed and no key (R1-3)
      const body = { name: LAB.name, kind: LAB.kind, model: "gpt-4.1-mini", base_url: LAB.base_url, price_in: 2, price_out: 8 };
      expect(writes).toEqual([{ method: "PUT", url: "/api/connections/1", body }]);
      await waitFor(() => expect(within(dialog).getByRole("combobox", { name: "Model for Lab OpenAI" })).toHaveValue("gpt-4.1-mini"));
    });

    it("shows the model as text when the provider gives no list", async () => {
      serve([LAB]);
      let answered: () => void = () => {};
      const done = new Promise<void>((resolve) => (answered = resolve));
      const served = vi.mocked(fetch).getMockImplementation()!;
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        const reply = await served(url, init);
        if (String(url) === "/api/connections/models") setTimeout(answered, 0); // after it is read
        return reply;
      });
      // not active, though it names models: the list is not used (R1-4)
      catalogue = { active: false, reason: "the provider refused the key (HTTP 401)", models: ["gpt-4.1", "gpt-4.1-mini"] };
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      await done;
      await new Promise((r) => setTimeout(r, 20));
      expect(within(dialog).queryByRole("combobox", { name: "Model for Lab OpenAI" })).toBeNull();
      expect(within(dialog).getByText("gpt-4.1")).toBeInTheDocument();
    });

    it("shows a green test result and keeps it when the dialog is opened again", async () => {
      serve([LAB]);
      render(<ModelConnectionsButton />);
      let dialog = await openDialog();
      await userEvent.click(await within(dialog).findByRole("button", { name: "Test Lab OpenAI" }));
      const badge = await within(dialog).findByText(/Connected in 85 ms/);
      expect(badge.closest(".llm-test")).toHaveClass("on");
      await userEvent.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      dialog = await openDialog();
      expect(await within(dialog).findByText(/Connected in 85 ms/)).toBeInTheDocument();
    });

    it("shows a test's answer that arrives after the dialog was closed (R1-2)", async () => {
      serve([LAB]);
      const served = vi.mocked(fetch).getMockImplementation()!;
      let release: () => void = () => {};
      const held = new Promise<void>((resolve) => (release = resolve));
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        if (String(url).endsWith("/check")) await held;
        return served(url, init);
      });
      render(<ModelConnectionsButton />);
      let dialog = await openDialog();
      await userEvent.click(await within(dialog).findByRole("button", { name: "Test Lab OpenAI" }));
      expect(await within(dialog).findByText("Testing the connection…")).toBeInTheDocument();
      await userEvent.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      release();
      await new Promise((r) => setTimeout(r, 20));
      dialog = await openDialog();
      expect(await within(dialog).findByText(/Connected in 85 ms/)).toBeInTheDocument();
      expect(within(dialog).getByRole("button", { name: "Test Lab OpenAI" })).toBeEnabled();
    });

    it("keeps the chosen model on screen while it is saved (R1-5)", async () => {
      const writes = serve([LAB]);
      const served = vi.mocked(fetch).getMockImplementation()!;
      let release: () => void = () => {};
      const held = new Promise<void>((resolve) => (release = resolve));
      vi.mocked(fetch).mockImplementation(async (url, init) => {
        if (init?.method === "PUT") await held;
        return served(url, init);
      });
      render(<ModelConnectionsButton />);
      const dialog = await openDialog();
      const pick = await within(dialog).findByRole("combobox", { name: "Model for Lab OpenAI" });
      await userEvent.selectOptions(pick, "gpt-4.1-mini");
      expect(pick).toHaveValue("gpt-4.1-mini");
      expect(pick).toBeDisabled();
      release();
      await waitFor(() => expect(writes).toHaveLength(1));
      await waitFor(() => expect(within(dialog).getByRole("combobox", { name: "Model for Lab OpenAI" })).toBeEnabled());
      expect(within(dialog).getByRole("combobox", { name: "Model for Lab OpenAI" })).toHaveValue("gpt-4.1-mini");
    });
  });
});
