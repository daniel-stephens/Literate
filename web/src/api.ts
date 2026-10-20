// Typed client for the LITERATE API (src/literate/api/app.py). Every call goes to /api/*, which
// Vite proxies to `literate serve`. Errors carry the API's own message ({"detail": ...}).

export type Status =
  | "not_started"
  | "drafting"
  | "awaiting_review"
  | "approved"
  | "sent_back"
  | "failed";

export interface ProjectStatus {
  slug: string;
  name: string;
  review_type: string;
  settings_bundle: string;
  protocol_version: number;
  checkpoint: string;
  status: Status;
  done: boolean;
  papers: number;
  decisions: number;
  answers: number;
  spent_usd: number;
  send_back_notes: string[];
}

export interface Draft {
  slug: string;
  checkpoint: string;
  // project checkpoint
  name?: string;
  review_type?: string;
  settings?: Record<string, unknown>;
  // document checkpoints
  note?: string;
  document?: "protocol" | "brief" | "query_plan" | "snowball" | "report";
  version?: number | null;
  text?: string;
  // later checkpoints add their own facts (papers, decisions, answers, calibration, …)
  [fact: string]: unknown;
}

export interface Approved {
  approved: string;
  checkpoint: string;
  status: Status;
  done: boolean;
  brief_version: number | null;
}

export interface ChatMessage {
  role: "user" | "agent" | "system";
  text: string;
  stage: string | null;
  time: string;
}

export interface ProposedAction {
  kind: "run" | "send_back";
  checkpoint: string;
  text: string;
  command: string;
}

export interface ChatReply {
  ok: boolean;
  reply: string | null;
  proposed: ProposedAction | null;
  stop_reason: string;
  reason: string | null;
  cost_usd: number;
}

export interface ScopingOutcome {
  ok: boolean;
  stop_reason: string;
  protocol_version: number | null;
  reason: string | null;
  cost_usd: number;
}

export interface Job {
  job_id: string;
  state: "running" | "done" | "failed";
  result?: ScopingOutcome | null;
  error?: string | null;
}

export interface PricedModel {
  id: string;
  input_usd: number;
  output_usd: number;
}

export interface RuntimeInfo {
  name: string;
  default_model: string | null;
  model_env: string | null;
  ready: boolean;
  reason: string | null;
  /** Models the cost tracker has prices for (USD per 1M tokens). */
  models?: PricedModel[];
}

export interface ServerConfig {
  runtimes: RuntimeInfo[];
  default_runtime: string | null;
  runtime_env: string;
  budget_usd: number | null;
  budget_env: string;
  /** What a model without a price is charged (USD per 1M tokens): the most expensive tier. */
  fallback_price?: { input_usd: number; output_usd: number };
  auto_approve: boolean;
  connectors: { name: string; ready: boolean; reason: string | null }[];
  problems: string[];
}

/** A review's own agent and databases; null is the server's default (every ready database). */
export interface ReviewConfig {
  runtime: string | null;
  model: string | null;
  databases: string[] | null;
}

/** One database's answer to a one-record live search. */
export interface ConnectorCheck {
  name: string;
  status: "ok" | "failed" | "skipped";
  reason: string | null;
  total: number | null;
  ms: number;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export const OFFLINE =
  "Can't reach the Literate server. Start it with `literate serve`, then this page reconnects.";

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, OFFLINE); // the browser's "Failed to fetch" says nothing useful
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (data === null && response.status >= 500) throw new ApiError(response.status, OFFLINE); // the dev proxy found no server
    throw new ApiError(response.status, detail(data) ?? `${method} ${path}: HTTP ${response.status}`);
  }
  return data as T;
}

function detail(data: unknown): string | null {
  if (data && typeof data === "object" && "detail" in data) {
    const value = (data as { detail: unknown }).detail;
    if (typeof value === "string") return value;
    if (Array.isArray(value)) {
      // FastAPI's own validation errors: a list of {loc, msg}
      return value.map((item) => (item as { msg?: string }).msg ?? String(item)).join("; ");
    }
  }
  return null;
}

const enc = encodeURIComponent;

export const api = {
  listProjects: () => call<{ projects: string[] }>("GET", "/projects"),
  createProject: (slug: string, name: string, reviewType: string) =>
    call<ProjectStatus>("POST", "/projects", { slug, name, review_type: reviewType }),
  status: (slug: string) => call<ProjectStatus>("GET", `/projects/${enc(slug)}`),
  draft: (slug: string, checkpoint: string) =>
    call<Draft>("GET", `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}`),
  approve: (slug: string, checkpoint: string, by: string) =>
    call<Approved>("POST", `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}/approve`, { by }),
  sendBack: (slug: string, checkpoint: string, by: string, note: string) =>
    call<{ status: Status }>(
      "POST",
      `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}/send-back`,
      { by, note },
    ),
  config: () => call<ServerConfig>("GET", "/config"),
  reviewConfig: (slug: string) => call<ReviewConfig>("GET", `/projects/${enc(slug)}/config`),
  saveReviewConfig: (slug: string, by: string, config: ReviewConfig) =>
    call<ReviewConfig>("PUT", `/projects/${enc(slug)}/config`, { by, ...config }),
  checkConnectors: () => call<{ connectors: ConnectorCheck[] }>("POST", "/config/connectors/check"),
  runScoping: (slug: string, request: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/run`, { request }),
  job: (slug: string, jobId: string) =>
    call<Job>("GET", `/projects/${enc(slug)}/jobs/${enc(jobId)}`),
  chatHistory: (slug: string) =>
    call<{ messages: ChatMessage[] }>("GET", `/projects/${enc(slug)}/chat`),
  chat: (slug: string, text: string) => call<ChatReply>("POST", `/projects/${enc(slug)}/chat`, { text }),
  eventsUrl: (slug: string) => `/api/projects/${enc(slug)}/events`,
  editProtocol: (slug: string, by: string, text: string) =>
    call<{ protocol_version: number; status: Status }>(
      "PUT",
      `/projects/${enc(slug)}/checkpoints/scoping/protocol`,
      { by, text },
    ),
};
