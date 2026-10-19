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
  document?: "protocol" | "brief";
  version?: number | null;
  text?: string;
}

export interface Approved {
  approved: string;
  checkpoint: string;
  status: Status;
  done: boolean;
  brief_version: number | null;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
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
  editProtocol: (slug: string, by: string, text: string) =>
    call<{ protocol_version: number; status: Status }>(
      "PUT",
      `/projects/${enc(slug)}/checkpoints/scoping/protocol`,
      { by, text },
    ),
};
