import { asReadOnlyMember } from "../../readOnlyMember.testing";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import StageView from "../../StageView";
import SynthesisPage from "./SynthesisPage";
import type { ProjectStatus } from "../../api";
import { OWN_MODEL_NEEDED } from "../../access";
import { withoutModelConnection } from "../../runHeld.testing";

function status(state: ProjectStatus["status"], changes: Partial<ProjectStatus> = {}): ProjectStatus {
  return {
    slug: "demo",
    name: "Demo review",
    review_type: "scoping",
    settings_bundle: "scoping",
    protocol_version: 1,
    checkpoint: "synthesis",
    status: state,
    done: false,
    papers: 2,
    decisions: 2,
    answers: 4,
    spent_usd: 0,
    send_back_notes: [],
    ...changes,
  };
}

const REPORT = { slug: "demo", checkpoint: "synthesis", document: "report", version: 2, text: "# Demo: literature review report\n\nThemes." };
const NO_REPORT = { slug: "demo", checkpoint: "synthesis", version: null };

type Call = { method: string; path: string };
let planFails = false;
let systematicPlan = false; // the plan view of a systematic review (quality_scoring)

/** A fake API; ``after`` is the status once a run has started. */
function server(first: ProjectStatus, draft: unknown, after: ProjectStatus = first, jobState = "running", result: unknown = null) {
  const calls: Call[] = [];
  let started = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = url.replace(/^\/api/, "");
      calls.push({ method, path });
      const json = (data: unknown, code = 200) => new Response(JSON.stringify(data), { status: code });
      if (method === "GET" && path === "/projects/demo") return json(started ? after : first);
      if (method === "GET" && path === "/projects/demo/checkpoints/synthesis") return json(draft);
      if (method === "POST" && path === "/projects/demo/checkpoints/synthesis/run") {
        started = true;
        return json({ job_id: "job-1" }, 202);
      }
      if (path === "/projects/demo/jobs/job-1") return json({ job_id: "job-1", state: jobState, result });
      if (path === "/projects/demo/reports")
        return json(
          systematicPlan
            ? { files: [{ name: "report.md", exists: true, modified: null, bytes: 10 }], report_version: 2 }
            : { files: [], report_version: null },
        );
      if (path === "/projects/demo/synthesis-plan" && planFails) return json({ detail: "plan view failed" }, 409);
      if (path === "/projects/demo/synthesis-plan")
        return json({ quality_scoring: systematicPlan, outcomes: [], blocked: null, latest: null, approved: null, certainty: null });
      if (path === "/projects/demo/reporting")
        return json({ registration: null, not_registered: false, funding: null, competing_interests: null });
      if (path === "/config") return json({ runtimes: [], connectors: [], problems: [] });
      if (path === "/projects/demo/config") return json({ runtime: null, model: null, databases: null });
      if (path === "/config/llm/check") return json({ runtime: null, active: true, reason: null, model: null, model_listed: null, models: [], base_url: null, ms: 1 });
      return json({ detail: `unexpected ${method} ${path}` }, 404);
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  planFails = false;
  systematicPlan = false;
});

async function open(person = "dana") {
  render(<StageView slug="demo" person={person} />);
  return screen.findByRole("heading", { level: 1, name: "Synthesis" });
}

/** Holds the answers to the paths ending in `end` back until the returned function is called. */
function hold(end: string): () => void {
  const sent = vi.mocked(fetch).getMockImplementation()!;
  let arrive = () => {};
  const held = new Promise<void>((resolve) => (arrive = resolve));
  vi.mocked(fetch).mockImplementation(async (url, init) => {
    if (String(url).endsWith(end)) await held;
    return sent(url, init);
  });
  return arrive;
}

describe("Synthesis page", () => {
  it("draws the page once the report and the plan have answered, not before (#964)", async () => {
    systematicPlan = true;
    const calls = server(status("awaiting_review", { review_type: "systematic" }), REPORT);
    const arrive = hold("/synthesis-plan");
    await open();
    expect(await screen.findByText("Loading the synthesis…")).toBeInTheDocument();
    await waitFor(() => expect(calls.some((c) => c.path === "/projects/demo/checkpoints/synthesis")).toBe(true));
    await screen.findByRole("link", { name: "report.md" }); // the downloads, asked for after the report, are in
    expect(screen.queryByRole("article", { name: "Report v2" })).toBeNull();
    arrive();
    expect(await screen.findByRole("article", { name: "Report v2" })).toBeInTheDocument();
    expect(screen.queryByText("Loading the synthesis…")).toBeNull();
  });

  it("opens a systematic review on its report, with the other parts in tabs (#1030)", async () => {
    systematicPlan = true;
    server(status("awaiting_review", { review_type: "systematic" }), REPORT);
    await open();
    expect(await screen.findByRole("article", { name: "Report v2" })).toBeInTheDocument();
    const tabs = within(screen.getByRole("tablist", { name: "Synthesis" }));
    expect(tabs.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Report v2", "Plan · to draft", "Certainty", "Reporting details"]);
    expect(tabs.getByRole("tab", { name: "Report v2" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("region", { name: "Synthesis plan" })).toBeNull(); // nothing above the report
    // what is typed in one tab is there on return
    await userEvent.click(tabs.getByRole("tab", { name: "Reporting details" }));
    expect(screen.queryByRole("article", { name: "Report v2" })).toBeNull();
    await userEvent.type(await screen.findByLabelText("Funding"), "A grant");
    await userEvent.click(tabs.getByRole("tab", { name: "Report v2" }));
    await userEvent.click(tabs.getByRole("tab", { name: "Reporting details" }));
    expect(screen.getByLabelText("Funding")).toBeVisible();
    expect(screen.getByLabelText("Funding")).toHaveValue("A grant");
  });

  it("says in its own tab that the reporting details cannot be loaded, and opens on the report", async () => {
    systematicPlan = true;
    server(status("awaiting_review", { review_type: "systematic" }), REPORT);
    const sent = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation(async (url, init) =>
      String(url).endsWith("/reporting") ? new Response(JSON.stringify({ detail: "away" }), { status: 503 }) : sent(url, init),
    );
    await open();
    expect(await screen.findByRole("article", { name: "Report v2" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Reporting details" }));
    expect(await screen.findByText(/Could not load the registration and funding/)).toBeVisible();
  });

  it("draws an earlier report only once the cost estimate above it has loaded or failed (#975)", async () => {
    server(status("not_started"), REPORT); // this server gives no estimate: it fails
    const arrive = hold("/cost-estimate?run=synthesis");
    await open();
    expect(await screen.findByRole("button", { name: "Write a new report" })).toBeEnabled();
    expect(await screen.findByText("Loading the report…")).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Report v2" })).toBeNull();
    arrive();
    expect(await screen.findByRole("article", { name: "Report v2" })).toBeInTheDocument();
  });

  it("keeps the report on screen when it is sent back, while the cost estimate loads (#975)", async () => {
    server(status("awaiting_review"), REPORT);
    const page = (state: ProjectStatus["status"], revision: number) => (
      <SynthesisPage slug="demo" person="dana" status={status(state)} revision={revision} onChanged={() => {}} />
    );
    const { rerender } = render(page("awaiting_review", 0));
    const report = await screen.findByRole("article", { name: "Report v2" });
    hold("/cost-estimate?run=synthesis"); // it never comes
    rerender(page("sent_back", 1));
    expect(await screen.findByTestId("earlier-report")).toHaveTextContent("the one you sent back");
    expect(screen.getByRole("article", { name: "Report v2" })).toBe(report); // the same one: nothing in it is lost
  });

  it("runs the agent from the page, with no terminal commands", async () => {
    const calls = server(status("not_started"), NO_REPORT, status("drafting"));
    await open();
    expect(screen.queryByText(/Continue in the terminal/)).not.toBeInTheDocument();
    expect(screen.queryByText(/literate /)).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Write the report" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/synthesis/run"))).toBe(true));
    // running: the button is disabled and the page says the agent is writing
    expect(await screen.findByRole("heading", { name: "The agent is writing the report" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Writing the report…" })).toBeDisabled();
  });

  it("shows why the last run stopped, with Run again", async () => {
    server(status("failed", { failure_reason: "invalid_output: 'research_questions' is a required property" }), NO_REPORT);
    await open();
    // the page is hidden, its buttons too, until all of it has loaded
    expect(await screen.findByRole("button", { name: "Run again" })).toBeEnabled();
    expect(screen.getByText(/The last run stopped: invalid_output/)).toBeVisible();
  });

  it("shows the job's failure when the run ends badly", async () => {
    server(status("not_started"), NO_REPORT, status("not_started"), "failed");
    await open();
    await userEvent.click(await screen.findByRole("button", { name: "Write the report" }));
    expect(await screen.findByText("the run failed", {}, { timeout: 3000 })).toBeInTheDocument();
  });

  it("shows a run that ended with the stage failed once, not twice", async () => {
    const reason = "invalid_output: 'research_questions' is a required property";
    server(status("not_started"), NO_REPORT, status("failed", { failure_reason: reason }), "done", { ok: false, reason });
    await open();
    await userEvent.click(await screen.findByRole("button", { name: "Write the report" }));
    expect(await screen.findByText(`The run stopped: ${reason}`, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Run again" })).toBeEnabled();
  });

  it("after a send back, shows the notes and runs again with them", async () => {
    server(status("sent_back", { send_back_notes: ["cite the 2024 papers too"] }), REPORT);
    await open();
    expect(await screen.findByText("cite the 2024 papers too")).toBeInTheDocument();
    // the page is hidden, its buttons too, until all of it has loaded
    expect(await screen.findByRole("button", { name: "Run again with your notes" })).toBeEnabled();
    expect(await screen.findByTestId("earlier-report")).toHaveTextContent("Report v2, the one you sent back");
  });

  it("names a report from before the review went back as earlier", async () => {
    server(status("not_started"), REPORT);
    await open();
    expect(await screen.findByTestId("earlier-report")).toHaveTextContent("written before the review changed");
    expect(screen.getByRole("button", { name: "Write a new report" })).toBeEnabled();
  });

  it("shows the report for approval, with Approve the report in the dock", async () => {
    server(status("awaiting_review"), REPORT);
    await open();
    const report = await screen.findByRole("article", { name: "Report v2" });
    // the report comes before the downloads
    const downloads = screen.getByRole("region", { name: "Downloads" });
    expect(report.compareDocumentPosition(downloads) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByTestId("earlier-report")).not.toBeInTheDocument();
    const dock = screen.getByRole("group", { name: "Your decision" });
    expect(within(dock).getByRole("button", { name: "Approve the report" })).toBeEnabled();
    expect(within(dock).getByText(/writes the exports/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Write|Run again/ })).not.toBeInTheDocument();
  });

  it("a scoping review has no synthesis plan or certainty table (H8-6b)", async () => {
    const calls = server(status("not_started"), NO_REPORT);
    await open();
    expect(await screen.findByRole("button", { name: "Write the report" })).toBeEnabled();
    await waitFor(() => expect(calls.some((c) => c.path === "/projects/demo/synthesis-plan")).toBe(true));
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Synthesis plan" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Certainty (adapted from GRADE)" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("synthesis-blocked")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("a failed plan request raises no alert on a scoping review", async () => {
    planFails = true;
    const calls = server(status("not_started"), NO_REPORT);
    await open();
    await waitFor(() => expect(calls.some((c) => c.path === "/projects/demo/synthesis-plan")).toBe(true));
    expect(await screen.findByRole("button", { name: "Write the report" })).toBeEnabled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("holds Write the report, with the reason, when the review has no model connection to run on (#995)", async () => {
    const calls = server(status("not_started"), NO_REPORT);
    withoutModelConnection();
    await open();
    const write = await screen.findByRole("button", { name: "Write the report" });
    await waitFor(() => expect(write).toHaveAttribute("title", OWN_MODEL_NEEDED));
    expect(write).toBeDisabled();
    expect(calls.filter((c) => c.path.endsWith("/run"))).toEqual([]);
  });

  it("offers a read-only member no run", async () => {
    server(status("not_started"), NO_REPORT);
    asReadOnlyMember();
    await open("rita");
    expect(await screen.findByRole("button", { name: "Write the report" })).toBeDisabled();
    expect(screen.getByText("Your role in this review is read-only.")).toBeInTheDocument();
  });

  it("says the review is complete without terminal commands, with the report and its downloads", async () => {
    server(status("approved", { checkpoint: "done", done: true }), REPORT);
    render(<StageView slug="demo" person="dana" />);
    expect(await screen.findByRole("heading", { name: "The review is complete" })).toBeInTheDocument();
    expect(screen.queryByText(/literate /)).not.toBeInTheDocument();
    expect(await screen.findByRole("article", { name: "Report v2" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Downloads" })).toBeInTheDocument();
    expect(screen.queryByTestId("earlier-report")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Write|Run again/ })).not.toBeInTheDocument();
  });

  it("keeps the tabs after sign-off, with nothing said to wait and the downloads after the report", async () => {
    const signedOff = status("approved", { review_type: "systematic", settings_bundle: "systematic", checkpoint: "done", done: true });
    systematicPlan = true;
    server(signedOff, REPORT);
    render(<StageView slug="demo" person="dana" view="synthesis" onView={() => {}} />);
    // on the Synthesis view the downloads come after the report (on the done view, before it)
    const report = await screen.findByRole("article", { name: /Report v2/ });
    const downloads = await screen.findByRole("region", { name: "Downloads" });
    expect(report.compareDocumentPosition(downloads) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["Report v2", "Plan", "Certainty", "Reporting details"]);
  });
});
