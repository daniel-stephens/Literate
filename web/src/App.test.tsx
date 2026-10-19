import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App, { PERSON_KEY } from "./App";
import { ApiError, api } from "./api";

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubFetch(handler: (method: string, path: string, body: unknown) => [number, unknown]) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const [code, data] = handler(
      init?.method ?? "GET",
      url.replace(/^\/api/, ""),
      init?.body ? JSON.parse(String(init.body)) : undefined,
    );
    return new Response(JSON.stringify(data), { status: code });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("App", () => {
  it("remembers the person's id", async () => {
    stubFetch(() => [200, { projects: [] }]);
    render(<App />);
    await userEvent.type(screen.getByLabelText("Your name"), "dana");
    expect(localStorage.getItem(PERSON_KEY)).toBe("dana");
  });

  it("creates a project and shows the API's error", async () => {
    stubFetch((method, path, body) => {
      if (method === "POST" && path === "/projects") {
        const slug = (body as { slug: string }).slug;
        if (slug === "Bad") return [422, { detail: "invalid project slug 'Bad'" }];
        return [201, {}];
      }
      if (path === "/projects") return [200, { projects: [] }];
      return [404, { detail: "not in this test" }];
    });
    render(<App />);
    await userEvent.type(screen.getByLabelText("Folder name"), "Bad");
    await userEvent.type(screen.getByLabelText("Name"), "Demo");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid project slug");
    await userEvent.clear(screen.getByLabelText("Folder name"));
    await userEvent.type(screen.getByLabelText("Folder name"), "demo");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(window.location.hash).toBe("#demo"));
  });
});

describe("App with a malformed hash", () => {
  it("shows the project picker instead of failing", async () => {
    stubFetch(() => [200, { projects: ["demo"] }]);
    window.location.hash = "%";
    render(<App />);
    expect(await screen.findByText("New review")).toBeInTheDocument();
  });
});

describe("api", () => {
  it("turns FastAPI validation errors into one message", async () => {
    stubFetch(() => [422, { detail: [{ msg: "Field required" }, { msg: "String too short" }] }]);
    await expect(api.status("demo")).rejects.toEqual(new ApiError(422, "Field required; String too short"));
  });

  it("encodes path parts and never sends an approver it was not given", async () => {
    const fetchMock = stubFetch(() => [200, {}]);
    await api.approve("demo", "gather.upload", "dana");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/projects/demo/checkpoints/gather.upload/approve",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ by: "dana" }) }),
    );
  });
});
