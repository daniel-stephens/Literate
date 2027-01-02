// Typed client for the LITERATE API (src/literate_server/routes; the route table is
// docs/port/routes.md). Every call goes to /api/*, which Vite proxies to the Django server
// (`make server`). Errors carry the API's own message ({"detail": ...}).
import type { Role } from "./access";
import { readOf, startRead } from "./data/reads";

export type Status =
  | "not_started"
  | "drafting"
  | "awaiting_review"
  | "approved"
  | "sent_back"
  | "failed";

/** A job the server has queued or is running for a project. */
export interface RunningJob {
  job_id: string;
  /** What it does, as the server names it: "run scoping", "try the criteria". */
  name: string;
  stage: string;
}

export interface ProjectStatus {
  slug: string;
  name: string;
  review_type: string;
  settings_bundle: string;
  protocol_version: number;
  checkpoint: string;
  /** The checkpoints the project's review type uses, in order (absent from older servers). */
  checkpoints?: string[];
  status: Status;
  done: boolean;
  papers: number;
  decisions: number;
  answers: number;
  spent_usd: number;
  send_back_notes: string[];
  /** Why the current checkpoint failed, while it is failed (absent from older servers). */
  failure_reason?: string | null;
  /** The job running for the project, null when there is none: until it ends the server refuses
   * every write (409), also once the draft awaits review (#953). Absent from older servers. */
  job?: RunningJob | null;
  /** Whether the server searches databases (`LITERATE_SEARCH=on`); absent from older servers, which search. */
  search?: boolean;
  /** The caller's role in the project (H12-2b); absent from older servers, where anyone may write. */
  role?: Role;
  /** Each time the provider moved a model name to another model during the review (H13-12);
   * absent from older servers. */
  model_changes?: ModelChange[];
  /** The project this one is an attempt of, and its last event copied (H13-4a); null for a first
   * project, absent from older servers. */
  attempt_of?: { slug: string; point: number } | null;
}

/** One project of a family of attempts (GET /projects/{slug}/attempts, H13-4a). */
export interface AttemptEntry {
  slug: string;
  name: string | null;
  /** Who made the attempt; null for the family's first project. */
  made_by: string | null;
  made_at: string;
  /** The project it was branched from, and that project's last event copied; null for the first. */
  parent: string | null;
  point: number | null;
  checkpoint: string | null;
  status: Status | null;
}

/** How far a checkpoint's per-paper work has got, counted from the log by the server (H13-3). */
export interface StageProgressFact {
  checkpoint: string;
  unit: "papers" | "studies";
  done: number;
  total: number;
  /** What "done" means here, to show with the numbers: "screened", "answered"… */
  what: string;
}

/** A model name that the provider moved to another model between two calls (H13-12). */
export interface ModelChange {
  runtime: string;
  /** The name the review asked for. */
  name: string;
  before: string;
  after: string;
  time: string;
  stage: string | null;
  calls_before: number;
  /** The change as a sentence. */
  message: string;
}

/** One model's price range for a run (H13-5). */
export interface CostRange {
  model: string;
  low_usd: number;
  high_usd: number;
  /** The review's own model, listed first. */
  configured: boolean;
  /** "connection": the review's model connection's own prices; "unpriced": a connection without prices (H13-6a). */
  price_source: "table" | "fallback" | "free" | "connection" | "unpriced";
}

/** What an agent run would cost before it starts (GET /projects/{slug}/cost-estimate, H13-5). */
export interface CostEstimate {
  run: string;
  checkpoint: string;
  items: number;
  unit: "paper" | "report" | "study" | "run";
  tokens_in_per_item: number;
  tokens_out_per_item: number;
  source: "history" | "defaults";
  history_runs: number;
  /** Null where the server cannot name them (the fake runtime has no model). */
  runtime: string | null;
  model: string | null;
  estimates: CostRange[];
  budget_usd: number;
  spent_usd: number;
  left_usd: number;
  /** Whether the configured model's high end fits what is left of the budget. */
  fits: "yes" | "maybe" | "no";
}

/** A project member and their role (GET /projects/{slug}/members, H12-2b). */
export interface Member {
  username: string;
  role: Role;
}

/** One criterion or question an amendment added, removed or changed. */
export interface ItemChange {
  id: string;
  change: "added" | "removed" | "changed";
}

/** A recorded amendment of the adopted protocol (H1-11b). */
export interface Amendment {
  from_version: number;
  version: number;
  by: string;
  reason: string;
  changes: {
    review_question: boolean;
    /** Absent in amendments recorded before research questions (H1-9b). */
    research_questions?: ItemChange[];
    criteria: ItemChange[];
    questions: ItemChange[];
    other: boolean;
  };
  /** The approved stage the review went back to, when the change touched one. */
  went_back_to: string | null;
}

/** Who did something to a protocol version, and when (H13-7). */
export interface ProtocolAct {
  by: string | null;
  time: string;
}

/** Records made under a protocol version at one stage, the agent's and people's apart. */
export interface RecordSplit {
  agent: number;
  people: number;
}

/** One protocol version: how it came about and what each stage recorded under it (H13-7). */
export interface ProtocolVersionHistory {
  version: number;
  time: string | null;
  in_force: boolean;
  /** It is, or once was, the protocol the review ran under. */
  adopted: boolean;
  drafted: ProtocolAct | null;
  edited: ProtocolAct | null;
  /** The person wrote it with no agent draft before it. */
  written: boolean;
  adopted_by: ProtocolAct | null;
  amendment: Amendment | null;
  amended: ProtocolAct | null;
  records: {
    searches: number;
    screening: RecordSplit;
    fulltext: RecordSplit;
    answers: RecordSplit;
    appraisals: RecordSplit;
  };
  /** Whether its records still count under the version in force; `null` if never adopted. */
  counts_now: { screening: boolean; answers: "all" | "some" | "none"; questions: string[] } | null;
}

/** One rule of a screening guide: a criterion id or "general", the rule, and the papers it came from. */
export interface GuideRule {
  id: string;
  criterion: string;
  text: string;
  from_papers: string[];
}

/** A screening guide version (H3-4): written by a person or the guide agent; used once adopted. */
export interface Guide {
  protocol_version: number;
  by: string;
  rules: GuideRule[];
}

/** A chosen paper whose person's label differs from what the agent said with the guide (H3-5). */
export interface RoundDisagreement {
  paper_id: string;
  round: number;
  guide_version: number | null;
  agent: "include" | "exclude" | "unsure" | null;
  human: "include" | "exclude" | "unsure";
  reason: string;
}

/** Where the learning rounds stand (GET /screening/rounds). */
export interface RoundsView {
  rounds: { round: number; guide_version: number | null; tried: number; picked: string[]; time: string | null }[];
  sample: string[];
  labelled: string[];
  size: number;
  can_start: boolean;
  /** No round exists and the classic calibration was labelled in full: rounds are not in use. */
  classic: boolean;
  why_not: string | null;
  waiting: string | null;
  disagreements: RoundDisagreement[];
}

/** A person's note on the screening as a whole. */
export interface ScreeningNote {
  text: string;
  by: string;
  time: string;
}

/** What the filter agent would decide on one paper in a criteria trial, or why it could not (H7-2). */
export interface TrialRow {
  paper_id: string;
  title: string;
  decision: "include" | "exclude" | "unsure" | null;
  criterion: string | null;
  reason: string;
}

/** A trial of the scoping draft's criteria on the person's papers; ``current`` if it tried the latest draft. */
export interface TrialView {
  trial: { protocol_version: number; rows: TrialRow[]; stopped: string | null; cost_usd: number };
  current: boolean;
}

/** One check of a model against the person's title/abstract decisions (H13-6b). */
export interface ModelCheck {
  model: string | null;
  runtime: string;
  connection: number | null;
  connection_name: string | null;
  /** The host the connection sent the papers to (H13-6c). */
  connection_host?: string | null;
  by: string;
  seed: number;
  size: number;
  papers: string[];
  n: number;
  agreement: number | null;
  kappa: number | null;
  disagreements: {
    paper_id: string;
    title: string;
    person: "include" | "exclude" | "unsure";
    model: "include" | "exclude" | "unsure";
    reason: string;
  }[];
  not_judged: string[];
  stopped: string | null;
  cost_usd: number;
  protocol_version: number;
  guide_version: number | null;
  time: string | null;
}

/** A person's own model connection (GET /connections, H13-6a); the key itself is never answered. */
export interface ModelConnection {
  id: number;
  name: string;
  kind: "openai" | "anthropic" | "openai-compatible";
  model: string;
  base_url: string | null;
  host: string;
  has_key: boolean;
  /** The key's last four characters, for a long key; null for a short one or none. */
  key_last4: string | null;
  /** USD per million tokens; both null: unpriced. */
  price_in: number | null;
  price_out: number | null;
  free: boolean;
}

/** What the connection form sends to list models (#1054): a typed key, or a saved connection's. */
export interface ModelListIn {
  kind: ModelConnection["kind"];
  base_url?: string | null;
  api_key?: string | null;
  connection_id?: number | null;
}

/** The models a key can use; ``reason`` says why there are none when the provider refused. */
export interface ModelList {
  active: boolean;
  reason: string | null;
  models: string[];
}

/** What a person sends for a connection. ``api_key``: omitted keeps the saved key, "" removes it. */
export interface ModelConnectionIn {
  name: string;
  kind: ModelConnection["kind"];
  model: string;
  base_url?: string | null;
  api_key?: string | null;
  price_in?: number | null;
  price_out?: number | null;
}

/** What to check: a runtime and model, or one of the person's own model connections. */
export interface ModelCheckRequest {
  runtime?: string;
  model?: string;
  connection?: number;
  size?: number;
  seed?: number;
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

/** A citation key the synthesis report uses, with its paper (H5-14). */
export interface Citation {
  key: string;
  paper_id: string;
  /** Short author-year text, e.g. "Smith et al., 2024". */
  label: string;
  title: string;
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
  /** On the scoping agent's restatement of an answer: the person's own words it restates. */
  quote?: string | null;
  /** On the scoping agent's question: why the answer matters, and a sample answer. */
  why?: string | null;
  example?: string | null;
  /** The first wording of an answer the person changed later; `text` is then the new one. */
  edited_from?: string | null;
}

export interface ProposedAction {
  kind: "run" | "send_back" | "start_scoping";
  checkpoint: string;
  text: string;
  /** The CLI command that does it; the web app acts with a button instead (#1084). */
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
  /** The run's outcome: every stage reports ok and, when it stopped early, a reason. */
  result?: (ScopingOutcome & Record<string, unknown>) | null;
  error?: string | null;
}

// ---- gather ---------------------------------------------------------------------------------

export interface LibraryPaper {
  id: string;
  title: string;
  year: number | null;
  pages: number | null;
}

/** A paper as the viewer shows it: a library record, a search result or a snowball candidate. */
export interface Paper {
  id: string;
  title: string;
  authors?: string[];
  year?: number | null;
  venue?: string | null;
  doi?: string | null;
  abstract?: string | null;
  source?: string;
  found_via?: string;
  url?: string | null;
  pdf_url?: string | null;
  pages?: number | null;
  /** An uploaded PDF the viewer can show. */
  has_pdf?: boolean;
  /** Page text extracted from that PDF. */
  has_text?: boolean;
  /** The record has an abstract (the filter agent screens on the title and the abstract). */
  has_abstract?: boolean;
  /** What is wrong with the text read from the PDF, a sentence each; empty or absent when it read
   * well (H13-11). */
  text_problems?: string[];
  /** The pages whose text was read from their picture by OCR; empty or absent for none (H13-11). */
  ocr_pages?: number[];
}

/** Sent on ``window`` when a paper's record changed in the viewer, so open library lists reload. */
export const PAPER_CHANGED = "literate:paper-changed";

/** A paper on an old direction, from when directions were tried in a database (taken out in #974). No page shows it. */
export interface PilotExample {
  id: string;
  title: string;
  year: number | null;
  venue: string | null;
  doi: string | null;
  url: string | null;
  abstract: string | null;
}

/** One direction the review could take. `pilot` is null, except on directions explored before #974; no page shows it. */
export interface Direction {
  id: string;
  title: string;
  review_question: string;
  finds: string;
  helps: string;
  scope: "narrow" | "medium" | "broad";
  query: string;
  pilot: { database: string | null; total: number | null; examples: PilotExample[]; reason: string | null } | null;
}

export interface Directions {
  version: number | null;
  request?: string;
  directions: Direction[];
  notes?: string | null;
}

export interface UploadResult {
  items: { file: string; ok: boolean; paper_id: string | null; title: string | null; duplicate: boolean; error: string | null }[];
  library_size: number;
  submitted: boolean;
  checkpoint: string;
  status: Status;
}

/** A query plan (``query_plan.vNNN.yaml``): concept blocks and one or more queries per database. */
export interface QueryPlan {
  protocol_version: number;
  concepts: { name: string; terms: string[] }[];
  queries: {
    database: string;
    query: string;
    rationale: string | null;
    /** Records the database returned when the person ran the query on its site (#1047). */
    retrieved?: number | null;
    /** When they ran it (YYYY-MM-DD), and who recorded it (#1047). */
    searched_on?: string | null;
    recorded_by?: string | null;
  }[];
  notes: string | null;
  /** What the queries leave out, as the query agent sees it (H13-1); absent in older plans. */
  perspectives?: { kind: "field" | "synonyms" | "opposing" | "other"; name: string; why: string; terms: string[] }[];
}

/** A database query help writes for (GET /query-help, #958); its label and notes live only there. */
export interface HelpDatabase {
  id: string;
  label: string;
  /** How its search reads a query. */
  syntax: string;
  /** Field tags and limits a query may use, each with what it searches. */
  fields: string[];
  /** How to get its results out, or what to do where there is no export. */
  export: string;
}

/** A count and the ids it counts (papers, or studies where it says so). */
export interface FlowIds {
  count: number;
  ids: string[];
}

/** The review's progress from library to report (``GET /flow``, #965, core/flowcounts.py). A null
 * count would give away a verdict the person may not see yet (blind screening), or belongs to a
 * step not reached: never show it as 0. */
export interface ReviewFlow {
  library: FlowIds;
  duplicates_removed: number;
  title_abstract: { screened: FlowIds; excluded: FlowIds | null; left: FlowIds };
  full_text: {
    sought: FlowIds;
    not_retrieved: FlowIds;
    read: FlowIds;
    excluded: { reason: string; text: string; count: number; ids: string[] }[] | null;
    left: FlowIds;
  } | null;
  included: FlowIds | null;
  review: {
    papers: number;
    answered: FlowIds;
    checked: FlowIds;
    left_to_answer: FlowIds;
    /** The approval gate's own list. */
    left_to_check: FlowIds;
    /** ``spot``: checked and left to check do not add up to the papers. */
    checks: "all" | "spot";
  } | null;
  appraisal: {
    studies: number;
    judged: FlowIds;
    confirmed: FlowIds;
    /** The approval gate's own list. */
    left_to_confirm: FlowIds;
    not_judged: FlowIds;
  } | null;
  report: { version: number | null; state: "not_started" | "drafting" | "awaiting_review" | "failed" | "signed_off" };
}

/** Query help (``GET /query-help``, #958): queries for the person to run themselves. */
export interface QueryHelp {
  databases: HelpDatabase[];
  /** The latest plan with its picked databases, null before the first draft. */
  plan: { version: number; plan: QueryPlan & { databases: string[]; by: string | null } } | null;
  not_run_here: string;
  /** Whether drafting and saving are taken now. */
  can_write: boolean;
  /** Why the latest draft failed, also one that ended with the page closed; null once a new draft
   * starts or one went well (#1003). An older server leaves it out. */
  last_failure?: string | null;
}

/** The latest gap analysis with the person's decision on each gap (``GET /gaps``, H13-2). */
export interface GapsView {
  analysis: {
    version: number;
    protocol_version: number;
    library_size: number;
    notes: string | null;
    gaps: {
      id: string;
      kind: string;
      missing: string;
      why: string;
      evidence: string;
      terms: string[];
      decision: { gap: string; decision: "accepted" | "dismissed"; by: string; note: string | null } | null;
    }[];
  } | null;
  library_now?: number;
  /** Why the latest analysis file could not be read. */
  error?: string;
}

/** A person's edit of the query plan (H13-1b): a query replaces ``was`` or, with ``add``, is new. */
export interface PlanEdit {
  queries: { database: string; query: string; was?: string; add?: boolean }[];
  remove: { database: string; query: string }[];
  /** The whole list of concepts with their keywords, when they changed. */
  concepts?: { name: string; terms: string[] }[];
  /** What running a query on its database's site gave (#1047); null clears a value. */
  results?: { database: string; query: string; retrieved: number | null; searched_on: string | null }[];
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
  /** The local runtime's default address. */
  base_url?: string;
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
  problems: string[];
  /** False when the server runs no model of its own: runs use the review's model connection only
   * (`LITERATE_SERVER_MODELS=off`, #990). Absent from older servers. */
  server_models?: boolean;
}

/** One line of what the scoping agent understood in the interview. */
export interface Understood {
  label: string;
  value: string;
  /** The person's own words the line rests on; empty when there are none. */
  quote?: string;
  /** The person wrote this line themselves. */
  edited?: boolean;
}

/** One interview turn before the draft (H1-8). */
export interface TalkReply {
  ok: boolean;
  reply: string | null;
  understanding: Understood[];
  ready: boolean;
  /** The question the agent holds until the person agrees with its restatement; null when it
   * asked at once (H9-1d). */
  pending?: string | null;
  /** Questions asked so far; a check-in is not counted (H1-9a). */
  questions_asked: number;
  /** The most it may ask now: 10, or 15 after the check-in at 10. */
  question_limit: number;
  stop_reason: string;
  reason: string | null;
  cost_usd: number;
}

/** One of the person's own documents for scoping, with the size of its extracted text. */
export interface Attachment {
  name: string;
  chars: number;
}

/** A review's own agent, databases and budget; null is the server's default (every ready database). */
export interface ReviewConfig {
  runtime: string | null;
  model: string | null;
  /** The local runtime's OpenAI-compatible address; null is the server's default. */
  base_url?: string | null;
  databases: string[] | null;
  /** The review's budget in USD; null is the server's (LITERATE_BUDGET_USD, also the most allowed). */
  budget_usd?: number | null;
  /** The id of the owner's model connection the review runs on (H13-6a); null: none. */
  connection?: number | null;
}

/** Whether an LLM provider answered, and which models it listed. */
export interface LlmCheck {
  runtime: string | null;
  active: boolean;
  reason: string | null;
  model: string | null;
  model_listed: boolean | null;
  models: string[];
  base_url: string | null;
  ms: number;
  /** Whether the model can call tools (Ollama says so); null when the server does not tell. */
  tools?: boolean | null;
}

export interface ReportFile {
  name: string;
  exists: boolean;
  bytes: number | null;
  /** ISO time it was written, or null. */
  modified: string | null;
}

export interface Reports {
  files: ReportFile[];
  report_version: number | null;
}

/** One answer option of an appraisal tool; one that needs a quote rests on what the paper says. */
export interface AppraisalAnswer {
  id: string;
  label: string;
  needs_quote: boolean;
}

/** One item of an appraisal tool: a screening question or a criterion. */
export interface AppraisalCriterion {
  id: string;
  text: string;
  domain?: string | null;
  guidance?: string | null;
}

/** The project's appraisal tool (H8-5), as the server's tool file gives it. */
export interface AppraisalTool {
  id: string;
  version: string;
  name: string;
  source: string;
  answers: AppraisalAnswer[];
  screening: { items: AppraisalCriterion[] } | null;
  criteria: AppraisalCriterion[];
  categories: { id: string; name: string; criteria: AppraisalCriterion[] }[];
}

/** A person's judgement of an item from before the study's newest agent run (#395): after a
 * send-back the run replaces every item, and this is what the person had decided. */
export interface AppraisalEarlier {
  judgement: string;
  reason: string;
  quote: string | null;
  /** The report the quote and page belong to: a study can have several, and it may not be the
   * one the new draft cites. */
  paper_id: string | null;
  page: number | null;
  /** How the earlier quote checked against that report. */
  quote_check: "exact" | "fuzzy" | "wrong_page" | "not_found" | null;
  by: string;
  /** ISO time it was made. */
  at: string;
  /** True when the person agreed with the agent's draft of the time, false for their own override. */
  confirmed: boolean;
}

/** One criterion's current judgement of one study: the agent's draft or a person's. */
export interface AppraisalRecord {
  id: string;
  study_id: string;
  paper_id: string;
  category: string | null;
  item_id: string;
  judgement: string;
  reason: string;
  quote: string | null;
  page: number | null;
  quote_check: "exact" | "fuzzy" | "wrong_page" | "not_found" | null;
  by: string;
  confirms: string | null;
  /** Set only beside an agent's draft; absent from older servers. */
  earlier?: AppraisalEarlier | null;
}

/** An item the agent did not judge validly (H8-10): a person judges it, as in an override. */
export interface AppraisalGap {
  item_id: string;
  category: string | null;
  reason: string;
  /** Absent from older servers. */
  earlier?: AppraisalEarlier | null;
}

/** An included study with its design and its judgements, failed quotes and unquoted answers first. */
export interface AppraisalStudy {
  study_id: string;
  report_ids: string[];
  primary_report: string;
  design: string | null;
  design_reason: string | null;
  judgements: AppraisalRecord[];
  confirmed: number;
  /** Items the agent left for a person, each with the reason; absent from older servers. */
  needs_person?: AppraisalGap[];
}

export interface AppraisalView {
  tool: AppraisalTool;
  studies: AppraisalStudy[];
}

/** What kind of source an imported search ran on (PRISMA 2020 item 6). */
export type ImportSourceType = "database" | "register" | "website" | "other";

/** Body of ``POST /projects/{slug}/imports``: the export file and the person's account of the search. */
export interface ImportIn {
  by: string;
  file: string;
  content_base64: string;
  source: string;
  query: string;
  /** The date the search was run, YYYY-MM-DD. */
  searched_on: string;
  platform?: string | null;
  limits?: string | null;
  filters?: string | null;
  source_type?: ImportSourceType;
}

/** What one import did (ingest/imports.py ImportReport). */
export interface ImportReport {
  run_id: string;
  file: string;
  records_in_file: number;
  added: number;
  duplicates: number;
  within_file_duplicates: number;
  enriched: number;
  library_size: number;
  submitted: boolean;
}

/** A merged import, as ``GET …/imports`` lists it: a search record without its records. */
export interface ImportRun {
  run_id: string;
  /** The source searched. */
  database: string;
  query: string;
  hits: number;
  file: string | null;
  searched_on: string | null;
  platform: string | null;
  limits: string | null;
  filters: string | null;
  source_type: ImportSourceType | null;
  records_in_file: number | null;
}

/** A screening decision as the server records it (a full-text one names one reason, H8-3). */
export interface ScreeningRecord {
  paper_id: string;
  stage: string;
  decision: "include" | "exclude" | "unsure";
  criterion: string;
  reason: string;
  confidence: number;
  by: string;
  checks?: { id: string; verdict: "met" | "not_met" | "unclear"; reason: string }[];
  note?: string | null;
}

/** One report sought at full text: retrieval, study and decisions (``GET …/fulltext``). */
export interface FulltextReport {
  paper: string;
  retrieval: "retrieved" | "not_retrieved" | "waiting";
  /** The id of the study the report belongs to, or its own id when unlinked. The id is the
   * primary report's when the link is made, and stays when the primary report later moves. */
  study: string;
  /** The study's primary report now (the report itself when unlinked; older servers omit it). */
  primary_report?: string;
  /** Every report of the study, this one included, also ones not sought at full text (#853;
   * older servers omit it). */
  study_reports?: string[];
  agent: ScreeningRecord | null;
  final: { decision: ScreeningRecord; source: "person" | "agent" } | null;
  /** The agent's verdict exists but waits for the person's blind decision (H8-4; older servers omit it). */
  hidden?: boolean;
}

/** The full-text boxes of the PRISMA 2020 flow diagram (core/fulltext.py FulltextCounts). */
export interface FulltextCounts {
  sought: number;
  not_retrieved: number;
  assessed: number;
  /** Reports excluded at full text, by reason (criterion id or "other"), in protocol order. */
  excluded: Record<string, number>;
  unsure: number;
  /** Sought reports with no full-text decision yet, with or without their text. */
  undecided: number;
  included_reports: number;
  included_studies: number;
}

export interface FulltextState {
  reports: FulltextReport[];
  counts: FulltextCounts;
}

/** A paper on which the person's blind decision and the agent's differ (core/dual.py Disagreement). */
export interface DualDisagreement {
  paper_id: string;
  /** The person's blind decision. */
  person: "include" | "exclude" | "unsure";
  person_criterion?: string;
  person_reason?: string;
  /** The agent's decision as it stood before the reveal. */
  agent: "include" | "exclude" | "unsure";
  agent_criterion?: string;
  agent_reason?: string;
  adjudication: "include" | "exclude" | "unsure" | null;
  adjudicated_by: string | null;
  adjudication_reason?: string | null;
  settled: boolean;
}

/** Independent blind screening at one screening checkpoint (core/dual.py PhaseReport). */
export interface DualPhase {
  stage: string;
  candidates: number;
  without_blind: string[];
  pairs: number;
  agreement: number | null;
  kappa: number | null;
  prevalence: number | null;
  final_includes: number;
  recall: number | null;
  disagreements: DualDisagreement[];
  unsettled: number;
}

/** ``GET /dual``: whether the review screens blind with two reviewers, and each phase (H8-4). */
export interface DualState {
  dual: boolean;
  phases: DualPhase[];
}

/** An outcome certainty is rated for (H8-6): the protocol's, or proposed by the plan. */
export interface Outcome {
  id: string;
  name: string;
  description?: string | null;
}

export type SynthesisMethod = "vote_counting_direction_of_effect" | "summarising_effect_estimates" | "narrative";

/** One synthesis group of a plan (SWiM items 1-3). */
export interface PlanGroup {
  id: string;
  name: string;
  rationale: string;
  outcome_ids: string[];
  metric: string;
  method: SynthesisMethod;
  method_reason: string;
}

/** A synthesis plan version (H8-6, SWiM). */
export interface SynthesisPlan {
  groups: PlanGroup[];
  heterogeneity: string;
  sensitivity: string;
  reporting_bias: string;
  /** Proposed only when the protocol names no outcomes. */
  outcomes: Outcome[];
}

export type CertaintyLevel = "very_low" | "low" | "moderate" | "high";
export type CertaintyDomain = "risk_of_bias" | "consistency" | "directness" | "imprecision" | "reporting_bias";

/** One outcome's certainty: its domains, the computed default and a person's override. */
export interface CertaintyRow {
  outcome_id: string;
  finding: string;
  study_ids: string[];
  domains: Record<CertaintyDomain, { rating: "no_serious" | "serious" | "very_serious" | "not_assessed"; reason: string; appraisal_ids: string[] }>;
  start: CertaintyLevel;
  start_reason: string;
  default: CertaintyLevel;
  override: { level: CertaintyLevel; reason: string; by: string; time: string } | null;
}

/** A review's registration (PRISMA 2020 item 24a). */
export interface Registration {
  registry: string;
  id: string;
  /** YYYY-MM-DD */
  registered_on: string;
}

/** The registration, funding and competing interests on record (H8-13); null where none. */
export interface ReportingDetails {
  registration: Registration | null;
  /** A person stated that the review is not registered (#747; older servers omit it). */
  not_registered?: boolean;
  funding: string | null;
  competing_interests: string | null;
}

/** The Synthesis page's plan and certainty state (GET /projects/{slug}/synthesis-plan). */
export interface SynthesisPlanView {
  /** Whether the review type has a plan (systematic); false leaves the page as it was. */
  quality_scoring: boolean;
  /** The adopted protocol's outcomes; empty when the plan proposes them. */
  outcomes: Outcome[];
  /** Why synthesis may not be drafted yet, or null. */
  blocked: string | null;
  latest: { version: number; plan: SynthesisPlan } | null;
  approved: { version: number; plan: SynthesisPlan; by: string; time: string; after_extraction: boolean } | null;
  certainty: { version: number; plan_version: number; rows: CertaintyRow[] } | null;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export const OFFLINE = "Can't reach the Literate server. It may be restarting: try again in a moment.";

/** The logged-in account (GET /auth/me, POST /auth/login; H12-1). */
export interface Account {
  username: string;
  admin: boolean;
}

/** Where this server sends papers and questions (GET /data-use, H12-4b), from its own config. */
export interface DataUse {
  providers: { runtime: string; host: string; on_this_server: boolean; default: boolean; models: string[]; note: string | null; connection?: string | null }[];
  stages: { stage: string; sends: string }[];
  search: { enabled: boolean; databases: { name: string; host: string }[] };
  storage: { files_dir: string; database_host: string | null; backup_bucket: string | null };
  policy: { written: boolean; text: string; problem: string | null };
  /** Where the Feedback button's comments go (H12-5b): the server's database and its backups. */
  feedback: string;
  /** Who pays for a run: the key of the review's model connection (#990). Absent from older servers. */
  billing?: string;
}

/** What the Feedback button sends (POST /feedback, H12-5b); the server adds who sent it. */
export interface FeedbackIn {
  kind: "problem" | "idea" | "other";
  text: string;
  page: string;
  project: string;
}

/** Every route but health and log-in answers 401 without a session (H12-1). */
export const NOT_LOGGED_IN = 401;

const loggedOutListeners = new Set<() => void>();
/** Bumped by every log-in, and by a changed password, which gives the session a new key (#994): a 401
 * to a request sent before it is about the old session, so it is not told to the listeners (it would
 * put the log-in form over the new session). */
let sessionEpoch = 0;

/** The session now: it changes at every log-in, so what is kept for one account (the person's
 * connections and their tests, #1066) is not shown to the next one in the same tab. */
export function currentSession(): number {
  return sessionEpoch;
}

/** Tell the listeners about a 401 to a request sent in session `sentIn`, unless it is an old one. */
function loggedOut(sentIn: number) {
  if (sentIn !== sessionEpoch) return;
  for (const listener of [...loggedOutListeners]) listener();
}

/** Call `listener` whenever the server answers 401 (the session ended); returns the unsubscribe. */
export function onLoggedOut(listener: () => void): () => void {
  loggedOutListeners.add(listener);
  return () => {
    loggedOutListeners.delete(listener);
  };
}

/** The CSRF token Django keeps in the `csrftoken` cookie; every write sends it back as X-CSRFToken. */
export function csrfToken(): string {
  const found = document.cookie.split("; ").find((part) => part.startsWith("csrftoken="));
  return found ? decodeURIComponent(found.slice("csrftoken=".length)) : "";
}

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

/** One request to the API. A read of a review is counted while it is under way (`data/reads.ts`). */
async function call<T>(method: string, path: string, body?: unknown, file?: Blob): Promise<T> {
  const slug = readOf(method, path);
  const ended = slug === null ? null : startRead(slug);
  try {
    return await send<T>(method, path, body, file);
  } finally {
    ended?.();
  }
}

async function send<T>(method: string, path: string, body?: unknown, file?: Blob): Promise<T> {
  const headers: Record<string, string> = {};
  if (file) headers["Content-Type"] = "application/pdf";
  else if (body !== undefined) headers["Content-Type"] = "application/json";
  if (!SAFE_METHODS.has(method)) headers["X-CSRFToken"] = csrfToken();
  const sentIn = sessionEpoch;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
      body: file ?? (body === undefined ? undefined : JSON.stringify(body)),
    });
  } catch {
    throw new ApiError(0, OFFLINE); // the browser's "Failed to fetch" says nothing useful
  }
  const data: unknown = await response.json().catch(() => null);
  if (response.status === NOT_LOGGED_IN && !path.startsWith("/auth/")) loggedOut(sentIn);
  if (response.ok && (path === "/auth/login" || path === "/auth/password")) sessionEpoch += 1;
  if (!response.ok) {
    if (data === null && response.status >= 500) throw new ApiError(response.status, OFFLINE); // the dev proxy found no server
    throw new ApiError(response.status, detail(data) ?? `${method} ${path}: HTTP ${response.status}`);
  }
  return data as T;
}

/** One chat turn with the reply streamed (#1088): `onText` gets the reply so far as it grows; the
 * answer is what `api.chat` gives. A refusal throws `ApiError` with its status, as `call` does. */
async function chatStream(
  slug: string,
  body: { text: string; paper?: string },
  onText: (soFar: string) => void,
): Promise<ChatReply> {
  const sentIn = sessionEpoch;
  let response: Response;
  try {
    response = await fetch(`/api/projects/${encodeURIComponent(slug)}/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, OFFLINE);
  }
  if (!response.ok || response.body === null) {
    const data: unknown = await response.json().catch(() => null);
    if (response.status === NOT_LOGGED_IN) loggedOut(sentIn);
    if (data === null && response.status >= 500) throw new ApiError(response.status, OFFLINE);
    throw new ApiError(response.status, detail(data) ?? `POST chat: HTTP ${response.status}`);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = "";
  let soFar = "";
  let ended = false;
  while (!ended) {
    let chunk: ReadableStreamReadResult<string>;
    try {
      chunk = await reader.read();
    } catch {
      throw new ApiError(0, OFFLINE); // the connection dropped mid-reply
    }
    ended = chunk.done;
    buffered += chunk.done ? "\n" : chunk.value; // the last line may come without its newline
    let end: number;
    while ((end = buffered.indexOf("\n")) >= 0) {
      const line = buffered.slice(0, end).trim();
      buffered = buffered.slice(end + 1);
      if (!line) continue;
      const item = JSON.parse(line) as { text?: string; reset?: string; done?: ChatReply; error?: string; status?: number };
      if (item.done !== undefined) return item.done;
      if (item.error !== undefined) throw new ApiError(item.status ?? 500, item.error);
      if (item.reset !== undefined) soFar = item.reset;
      else if (item.text !== undefined) soFar += item.text;
      onText(soFar);
    }
  }
  throw new ApiError(0, OFFLINE); // the stream ended without an answer
}

function detail(data: unknown): string | null {
  if (data && typeof data === "object" && "detail" in data) {
    const value = (data as { detail: unknown }).detail;
    if (typeof value === "string") return value;
    if (Array.isArray(value)) {
      // the server's own validation errors (django-ninja): a list of {loc, msg}
      return value.map((item) => (item as { msg?: string }).msg ?? String(item)).join("; ");
    }
  }
  return null;
}

const enc = encodeURIComponent;
const statusAsked = new Map<string, Promise<ProjectStatus>>();

export const api = {
  /** Who is logged in; 401 when nobody is. Also sets the CSRF cookie the log-in form needs. */
  me: () => call<Account>("GET", "/auth/me"),
  /** Change the caller's own password (#994); the person's other sessions are logged out. */
  changePassword: (current: string, next: string) =>
    call<Record<string, never>>("POST", "/auth/password", { current, new: next }),
  login: (username: string, password: string) => call<Account>("POST", "/auth/login", { username, password }),
  logout: () => call<Record<string, never>>("POST", "/auth/logout"),
  /** ``project``: also the hosts of the connections that project runs on or was checked against. */
  dataUse: (project?: string) =>
    call<DataUse>("GET", project ? `/data-use?project=${enc(project)}` : "/data-use"),
  /** The logged-in person's own model connections (H13-6a). */
  connections: () => call<ModelConnection[]>("GET", "/connections"),
  addConnection: (body: ModelConnectionIn) => call<ModelConnection>("POST", "/connections", body),
  updateConnection: (id: number, body: ModelConnectionIn) =>
    call<ModelConnection>("PUT", `/connections/${id}`, body),
  deleteConnection: (id: number) => call<null>("DELETE", `/connections/${id}`),
  /** Ask the provider for its models with the connection's own key; spends no tokens (#1043). */
  checkConnection: (id: number) => call<LlmCheck>("POST", `/connections/${id}/check`),
  /** The models a typed key, or a saved connection's key, can use; spends no tokens (#1054). */
  listModels: (body: ModelListIn) => call<ModelList>("POST", "/connections/models", body),
  /** Send a comment from the Feedback button; the server saves it with the logged-in user. */
  sendFeedback: (feedback: FeedbackIn) => call<{ id: number }>("POST", "/feedback", feedback),
  /** ``attempt_of``: for each listed attempt, the project it came from (absent from older servers). */
  listProjects: () => call<{ projects: string[]; attempt_of?: Record<string, string> }>("GET", "/projects"),
  /** The family of attempts ``slug`` belongs to; any member may read it (H13-4a). */
  attempts: (slug: string) =>
    call<{ root: string | null; projects: AttemptEntry[] }>("GET", `/projects/${enc(slug)}/attempts`),
  /** Branch ``slug`` into a new attempt; an owner or reviewer only. The original is not changed. */
  startAttempt: (slug: string, by: string, name: string, note: string) =>
    call<AttemptEntry>("POST", `/projects/${enc(slug)}/attempts`, { by, name, note }),
  createProject: (slug: string, name: string, reviewType: string) =>
    call<ProjectStatus>("POST", "/projects", { slug, name, review_type: reviewType }),
  /** Asked for by the page and the chat at the same moment, after every burst of events: one request
   * answers both. Only calls made in the same step share it, so nobody gets an older answer. */
  status: (slug: string): Promise<ProjectStatus> => {
    const asked = statusAsked.get(slug);
    if (asked) return asked;
    const asking = call<ProjectStatus>("GET", `/projects/${enc(slug)}`);
    statusAsked.set(slug, asking);
    queueMicrotask(() => statusAsked.delete(slug));
    return asking;
  },
  /** Every protocol version, oldest first, with its history and its records (H13-7). */
  protocolVersions: (slug: string) =>
    call<{ in_force: number; versions: ProtocolVersionHistory[] }>("GET", `/projects/${enc(slug)}/protocol/versions`),
  /** One protocol version's text (YAML). */
  protocolVersion: (slug: string, version: number) =>
    call<{ version: number; text: string }>("GET", `/projects/${enc(slug)}/protocol/versions/${version}`),
  /** The project's members and the caller's own role; any member may read it. */
  members: (slug: string) => call<{ members: Member[]; role: Role }>("GET", `/projects/${enc(slug)}/members`),
  /** Add a person to the project or change their role (owners only). */
  setMember: (slug: string, username: string, role: Role) =>
    call<Member>("PUT", `/projects/${enc(slug)}/members/${enc(username)}`, { role }),
  removeMember: (slug: string, username: string) =>
    call<{ removed: string }>("DELETE", `/projects/${enc(slug)}/members/${enc(username)}`),
  /** The usernames of the active accounts, for the members picker. */
  users: () => call<{ users: string[] }>("GET", "/users"),
  draft: (slug: string, checkpoint: string) =>
    call<Draft>("GET", `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}`),
  /** Papers done and papers there are at a checkpoint; `null` when it has no per-paper work. */
  progress: (slug: string, checkpoint: string) =>
    call<{ progress: StageProgressFact | null }>("GET", `/projects/${enc(slug)}/progress/${enc(checkpoint)}`),
  approve: (slug: string, checkpoint: string, by: string) =>
    call<Approved>("POST", `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}/approve`, { by }),
  sendBack: (slug: string, checkpoint: string, by: string, note: string) =>
    call<{ checkpoint: string; status: Status }>(
      "POST",
      `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}/send-back`,
      { by, note },
    ),
  config: () => call<ServerConfig>("GET", "/config"),
  /** What the agent run ``run`` would cost, the budget and what is left (H13-5); ``size`` for
   * a run that takes one (a model check, H13-6b). */
  costEstimate: (slug: string, run: string, size?: number) =>
    call<CostEstimate>(
      "GET",
      `/projects/${enc(slug)}/cost-estimate?run=${enc(run)}${size === undefined ? "" : `&size=${size}`}`,
    ),
  reviewConfig: (slug: string) => call<ReviewConfig>("GET", `/projects/${enc(slug)}/config`),
  saveReviewConfig: (slug: string, by: string, config: ReviewConfig) =>
    call<ReviewConfig>("PUT", `/projects/${enc(slug)}/config`, { by, ...config }),
  checkLlm: (runtime: string | null, model: string | null, baseUrl: string | null) =>
    call<LlmCheck>("POST", "/config/llm/check", { runtime, model, base_url: baseUrl }),
  runScoping: (slug: string, request: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/run`, { request }),
  /** Run a later checkpoint's agent as a job. */
  run: (slug: string, checkpoint: string, request = "") =>
    call<{ job_id: string }>(
      "POST",
      `/projects/${enc(slug)}/checkpoints/${enc(checkpoint)}/run`,
      request.trim() ? { request: request.trim() } : {},
    ),
  /** Return the review to an earlier checkpoint; it awaits the person's review again. */
  goBack: (slug: string, by: string, to: string, note = "") =>
    call<{ checkpoint: string; status: Status }>("POST", `/projects/${enc(slug)}/go-back`, { by, to, note }),
  /** The databases query help writes for and its latest plan (#958). */
  queryHelp: (slug: string) => call<QueryHelp>("GET", `/projects/${enc(slug)}/query-help`),
  flow: (slug: string) => call<ReviewFlow>("GET", `/projects/${enc(slug)}/flow`),
  /** Draft a query per picked database as a job, or revise the saved plan. */
  draftQueries: (slug: string, databases: string[], request: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/query-help/run`, { databases, request }),
  /** Save the person's edits of version ``base`` of the plan as the next version, at once; a 409 when there is a newer one. */
  saveQueries: (slug: string, by: string, base: number, edit: PlanEdit) =>
    call<NonNullable<QueryHelp["plan"]>>("PUT", `/projects/${enc(slug)}/query-help`, { by, base_version: base, ...edit }),
  /** The latest gap analysis of the library, with decisions (H13-2). */
  gaps: (slug: string) => call<GapsView>("GET", `/projects/${enc(slug)}/gaps`),
  /** Run the gap agent as a job; it takes no request (it works without the person's view). */
  runGaps: (slug: string) => call<{ job_id: string }>("POST", `/projects/${enc(slug)}/gaps/run`, {}),
  decideGap: (slug: string, by: string, version: number, gap: string, decision: "accepted" | "dismissed", note: string | null) =>
    call<{ decision: string }>("POST", `/projects/${enc(slug)}/gaps/decide`, { by, version, gap, decision, note }),
  /** Upload one PDF; the server ingests it before answering. ``part`` places it in a batch (#232):
   * ``"open"`` leaves the upload step drafting (every file but the last), ``"last"`` closes the
   * batch, and the default is a file on its own. */
  upload: (slug: string, file: File, by: string, part: "alone" | "open" | "last" = "alone") =>
    call<UploadResult>(
      "PUT",
      `/projects/${enc(slug)}/files/${enc(file.name)}?by=${enc(by)}${part === "open" ? "&submit=false" : part === "last" ? "&batch=true" : ""}`,
      undefined,
      file,
    ),
  /** Submit gather.upload with the papers already in the library, uploading nothing. */
  submitLibrary: (slug: string, by: string) =>
    call<{ summary: string; status: Status }>("POST", `/projects/${enc(slug)}/checkpoints/gather.upload/submit`, { by }),
  /** Record a person's screening decisions; ``criterion`` is criterion ids joined by commas, or "manual". */
  decide: (
    slug: string,
    by: string,
    rows: { paper: string; decision: string; criterion: string; reason: string; note?: string }[],
  ) =>
    call<{ recorded: unknown[] }>("POST", `/projects/${enc(slug)}/decisions`, { by, rows }),
  /** The adopted screening guide (null for none) and every version's number (H3-4). */
  screeningGuide: (slug: string) =>
    call<{ adopted: (Guide & { version: number }) | null; versions: number[] }>("GET", `/projects/${enc(slug)}/screening/guide`),
  guideVersion: (slug: string, version: number) =>
    call<Guide & { version: number }>("GET", `/projects/${enc(slug)}/screening/guide/${version}`),
  /** The guide agent drafts the next guide version from the person's screening, as a job; not adopted. */
  draftGuide: (slug: string, request = "") =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/screening/guide/draft`, request.trim() ? { request: request.trim() } : {}),
  adoptGuide: (slug: string, by: string, version: number) =>
    call<Guide & { version: number }>("POST", `/projects/${enc(slug)}/screening/guide/adopt`, { by, version }),
  screeningNotes: (slug: string) => call<{ notes: ScreeningNote[] }>("GET", `/projects/${enc(slug)}/screening/notes`),
  addScreeningNote: (slug: string, by: string, text: string) =>
    call<{ note: ScreeningNote }>("POST", `/projects/${enc(slug)}/screening/notes`, { by, text }),
  /** The person's overturns, how many the latest guide has not seen, and stale agent decisions (H3-7). */
  overturns: (slug: string) =>
    call<{ overturns: unknown[]; since_guide: number; batch: number; stale: number }>(
      "GET",
      `/projects/${enc(slug)}/screening/overturns`,
    ),
  /** Re-screen the agent's own decisions made under an older guide, as a job (H3-7). */
  rescreen: (slug: string, by: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/screening/rescreen`, { by }),
  /** Go ahead after a failed blind check, with a reason the checklist reports (H3-6). */
  acceptCheck: (slug: string, by: string, reason: string) =>
    call<{ accepted: string | null }>("POST", `/projects/${enc(slug)}/screening/check/accept`, { by, reason }),
  /** Check a model against the person's decided papers, as a job (H13-6b). */
  checkModel: (slug: string, by: string, body: ModelCheckRequest) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/screening/model-check`, { by, ...body }),
  /** The latest model checks, newest first (H13-6b). */
  modelChecks: (slug: string) => call<{ checks: ModelCheck[] }>("GET", `/projects/${enc(slug)}/screening/model-check`),
  /** Draw a random sample of the agent's excludes for the miss-rate check (H13-9). */
  startMissRate: (slug: string, by: string, size: number) =>
    call<{ sample: string[] }>("POST", `/projects/${enc(slug)}/screening/miss-rate`, { by, size }),
  /** Where the learning rounds stand; never a pool verdict on an unlabelled paper (H3-5). */
  rounds: (slug: string) => call<RoundsView>("GET", `/projects/${enc(slug)}/screening/rounds`),
  /** Start the next learning round as a job: the agent tries a pool, the least sure are chosen. */
  startRound: (slug: string) => call<{ job_id: string }>("POST", `/projects/${enc(slug)}/screening/rounds`, {}),
  /** Confirm the agent's current decisions on ``papers`` as the person's own. */
  confirm: (slug: string, by: string, papers: string[]) =>
    call<{ confirmed: unknown[]; skipped: string[] }>("POST", `/projects/${enc(slug)}/confirmations`, { by, papers }),
  /** Submit filter or review done by people alone. */
  submit: (slug: string, checkpoint: "filter" | "review", by: string) =>
    call<{ summary: string; status: Status }>("POST", `/projects/${enc(slug)}/checkpoints/${checkpoint}/submit`, { by }),
  /** Record a person's own answers (quote-checked on the server); found false is "not reported". */
  answers: (
    slug: string,
    by: string,
    rows: { paper: string; question: string; found: boolean; answer: string; quote: string | null; page: number | null }[],
  ) => call<{ recorded: { quote_check: string | null }[] }>("POST", `/projects/${enc(slug)}/answers`, { by, rows }),
  /** Verify the agent's current answer as the person's. */
  verify: (slug: string, by: string, paper: string, question: string) =>
    call<{ recorded: unknown }>("POST", `/projects/${enc(slug)}/answers/verify`, { by, paper, question }),
  note: (slug: string, paper: string) =>
    call<{ paper_id: string; text: string | null }>("GET", `/projects/${enc(slug)}/notes/${enc(paper)}`),
  saveNote: (slug: string, by: string, paper: string, text: string) =>
    call<{ paper_id: string }>("PUT", `/projects/${enc(slug)}/notes/${enc(paper)}`, { by, text }),
  papers: (slug: string) => call<{ papers: Paper[] }>("GET", `/projects/${enc(slug)}/papers`),
  paper: (slug: string, id: string) => call<Paper>("GET", `/projects/${enc(slug)}/papers/${enc(id)}`),
  setAbstract: (slug: string, by: string, id: string, text: string) =>
    call<Paper>("PUT", `/projects/${enc(slug)}/papers/${enc(id)}/abstract`, { by, text }),
  pages: (slug: string, id: string) =>
    call<{ pages: { page: number; text: string }[] }>("GET", `/projects/${enc(slug)}/papers/${enc(id)}/pages`),
  pdfUrl: (slug: string, id: string) => `/api/projects/${enc(slug)}/papers/${enc(id)}/pdf`,
  /** The export files and the latest report, with whether each has been written. */
  reports: (slug: string) => call<Reports>("GET", `/projects/${enc(slug)}/reports`),
  /** Write every export file now (PRISMA, BibTeX and the CSV tables). */
  exportAll: (slug: string) => call<{ files: string[] }>("POST", `/projects/${enc(slug)}/export`),
  reportUrl: (slug: string, name: string) => `/api/projects/${enc(slug)}/reports/${enc(name)}`,
  /** One export file's text, for the Downloads panel's viewer; errors carry the API's message. */
  reportText: async (slug: string, name: string): Promise<string> => {
    let response: Response;
    const sentIn = sessionEpoch;
    try {
      response = await fetch(`/api/projects/${enc(slug)}/reports/${enc(name)}`);
    } catch {
      throw new ApiError(0, OFFLINE);
    }
    if (response.status === NOT_LOGGED_IN) loggedOut(sentIn);
    if (!response.ok) {
      const data: unknown = await response.json().catch(() => null);
      if (data === null && response.status >= 500) throw new ApiError(response.status, OFFLINE);
      throw new ApiError(response.status, detail(data) ?? `GET ${name}: HTTP ${response.status}`);
    }
    return response.text();
  },
  /** One interview turn before the draft: the reply, the summary so far and whether it can draft. With `edit`, the time of one of the person's earlier answers, `text` is
   * that answer's new wording, changed in `by`'s name; the agent replies to the change. */
  talk: (slug: string, text: string, edit?: { time: string; by: string }) =>
    call<TalkReply>(
      "POST",
      `/projects/${enc(slug)}/checkpoints/scoping/talk`,
      edit ? { text, edit: edit.time, by: edit.by } : { text },
    ),
  /** Change, add or (with an empty value) remove one line of the interview's summary. */
  editUnderstanding: (slug: string, by: string, label: string, value: string) =>
    call<{ understanding: Understood[] }>("PUT", `/projects/${enc(slug)}/checkpoints/scoping/understanding`, {
      by,
      label,
      value,
    }),
  /** Post the interview's opening messages if the scoping chat has not started (no model call). */
  openScoping: (slug: string) =>
    call<{ opened: boolean; messages: string[] }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/open`),
  /** The person agrees with the agent's restatement: their yes and the held question are posted. */
  confirmScoping: (slug: string, by: string) =>
    call<{ question: string | null }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/confirm`, { by }),
  /** What the scoping agent understood in the interview, and whether it can draft. */
  understanding: (slug: string) =>
    call<{
      understanding: Understood[];
      ready: boolean;
      /** The agent restated the last answer and holds its next question for the person's yes. */
      pending?: boolean;
      questions_asked: number;
      question_limit: number;
    }>(
      "GET",
      `/projects/${enc(slug)}/checkpoints/scoping/understanding`,
    ),
  /** Revise the draft awaiting review from the person's message (sent back now, redrafted as a job). */
  revise: (slug: string, by: string, text: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/revise`, { by, text }),
  /** Propose directions (a job); the stage does not move. */
  explore: (slug: string, request: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/explore`, { request }),
  directions: (slug: string) => call<Directions>("GET", `/projects/${enc(slug)}/checkpoints/scoping/directions`),
  /** Draft the protocol for one direction (a scoping run). */
  draftDirection: (slug: string, id: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/directions/${enc(id)}/draft`, {}),
  acceptSuggestion: (slug: string, id: string, by: string) =>
    call<{ protocol_version: number; status: Status }>(
      "POST",
      `/projects/${enc(slug)}/checkpoints/scoping/suggestions/${enc(id)}/accept`,
      { by },
    ),
  job: (slug: string, jobId: string) =>
    call<Job>("GET", `/projects/${enc(slug)}/jobs/${enc(jobId)}`),
  /** The latest trial of the scoping draft's criteria on the library, or null (H7-2). */
  criteriaTrial: (slug: string) => call<TrialView | null>("GET", `/projects/${enc(slug)}/checkpoints/scoping/criteria-trial`),
  /** Try the scoping draft's criteria on the library's papers, as a job; records no decision. */
  tryCriteria: (slug: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/checkpoints/scoping/criteria-trial`, {}),
  attachments: (slug: string) => call<{ attachments: Attachment[] }>("GET", `/projects/${enc(slug)}/attachments`),
  attach: (slug: string, by: string, file: File) =>
    call<Attachment>("PUT", `/projects/${enc(slug)}/attachments/${enc(file.name)}?by=${enc(by)}`, undefined, file),
  detach: (slug: string, by: string, name: string) =>
    call<{ removed: string }>("DELETE", `/projects/${enc(slug)}/attachments/${enc(name)}?by=${enc(by)}`),
  chatHistory: (slug: string) =>
    call<{ messages: ChatMessage[] }>("GET", `/projects/${enc(slug)}/chat`),
  /** `paper` is the id of the paper on the person's screen, when one is (H5-12). */
  chat: (slug: string, text: string, paper?: string) =>
    call<ChatReply>("POST", `/projects/${enc(slug)}/chat`, paper === undefined ? { text } : { text, paper }),
  /** `chat`, with the reply streamed to `onText` as it is written (#1088). */
  chatStream: (slug: string, text: string, paper: string | undefined, onText: (soFar: string) => void) =>
    chatStream(slug, paper === undefined ? { text } : { text, paper }, onText),
  eventsUrl: (slug: string) => `/api/projects/${enc(slug)}/events`,
  editProtocol: (slug: string, by: string, text: string) =>
    call<{ protocol_version: number; status: Status }>(
      "PUT",
      `/projects/${enc(slug)}/checkpoints/scoping/protocol`,
      { by, text },
    ),
  /** Amend the adopted protocol after scoping is approved: the next version, adopted at once.
   * ``baseVersion`` is the version the edit started from; the server refuses the amendment when
   * another is in force now (#324). */
  amend: (slug: string, by: string, text: string, reason: string, baseVersion?: number | null) =>
    call<Amendment & { checkpoint: string; status: Status }>(
      "POST",
      `/projects/${enc(slug)}/protocol/amendments`,
      { by, text, reason, ...(baseVersion ? { base_version: baseVersion } : {}) },
    ),
  amendments: (slug: string) =>
    call<{ amendments: Amendment[] }>("GET", `/projects/${enc(slug)}/protocol/amendments`),
  /** The appraisal tool and every included study with its current judgements (H8-5). */
  appraisal: (slug: string) => call<AppraisalView>("GET", `/projects/${enc(slug)}/appraisal`),
  /** Run the appraisal agent as a job. */
  runAppraisal: (slug: string) => call<{ job_id: string }>("POST", `/projects/${enc(slug)}/appraisal/run`, {}),
  /** Confirm the agent's current judgement of one item as it is. */
  confirmJudgement: (slug: string, by: string, study: string, item: string) =>
    call<{ recorded: AppraisalRecord }>("POST", `/projects/${enc(slug)}/appraisal/confirm`, { by, study, item }),
  /** Confirm every judgement of a study; ones whose quote was not found come back as skipped. */
  confirmStudy: (slug: string, by: string, study: string) =>
    call<{ recorded: AppraisalRecord[]; skipped: string[] }>("POST", `/projects/${enc(slug)}/appraisal/confirm-study`, { by, study }),
  /** A person's own judgement of one item, with a reason; a quote (checked) when the answer needs one. */
  overrideJudgement: (
    slug: string,
    by: string,
    row: { study: string; item: string; judgement: string; reason: string; quote: string | null; paper: string | null; page: number | null },
  ) => call<{ recorded: AppraisalRecord }>("POST", `/projects/${enc(slug)}/appraisal/override`, { by, ...row }),
  /** A person corrects a study's design, with the reason (H8-10). */
  correctDesign: (slug: string, by: string, study: string, design: string, reason: string) =>
    call<{ recorded: unknown }>("POST", `/projects/${enc(slug)}/appraisal/design`, { by, study, design, reason }),
  /** The merged imports of database exports, and any whose record cannot be read (H8-2). */
  imports: (slug: string) =>
    call<{ imports: ImportRun[]; missing: { run_id: string; reason: string }[] }>("GET", `/projects/${enc(slug)}/imports`),
  /** Import a database export at gather.upload; 422 with the reason when refused. */
  importExport: (slug: string, body: ImportIn) =>
    call<ImportReport & { checkpoint: string; status: Status }>("POST", `/projects/${enc(slug)}/imports`, body),
  /** Each report sought at full text and the PRISMA 2020 full-text counts (H8-3). */
  fulltext: (slug: string) => call<FulltextState>("GET", `/projects/${enc(slug)}/fulltext`),
  /** Start the full-text agent as a job. */
  runFulltext: (slug: string) => call<{ job_id: string }>("POST", `/projects/${enc(slug)}/fulltext/run`, {}),
  /** A person's full-text decision; an exclusion's ``criterion`` is one criterion id or "other". */
  decideFulltext: (
    slug: string,
    by: string,
    row: { paper: string; decision: string; criterion: string; reason: string; note?: string },
  ) => call<{ recorded: ScreeningRecord }>("POST", `/projects/${enc(slug)}/fulltext/decisions`, { by, ...row }),
  /** Confirm the agent's current full-text decisions on ``papers`` as the person's. */
  confirmFulltext: (slug: string, by: string, papers: string[]) =>
    call<{ confirmed: ScreeningRecord[] }>("POST", `/projects/${enc(slug)}/fulltext/confirmations`, { by, papers }),
  /** Mark a sought report not retrieved (or retrieved after all), with a reason. */
  markRetrieval: (slug: string, by: string, paper: string, status: "retrieved" | "not_retrieved", reason: string) =>
    call<{ retrieval: unknown }>("POST", `/projects/${enc(slug)}/fulltext/retrievals`, { by, paper, status, reason }),
  /** Link reports of one study, naming its primary report; they count as one study. */
  linkStudy: (slug: string, by: string, reports: string[], primary: string) =>
    call<{ study: unknown }>("POST", `/projects/${enc(slug)}/fulltext/studies`, { by, reports, primary }),
  /** Take reports out of the studies they are linked in; the others stay linked (#772). */
  unlinkStudy: (slug: string, by: string, reports: string[]) =>
    call<{ studies: unknown[] }>("POST", `/projects/${enc(slug)}/fulltext/studies/unlink`, { by, reports }),
  /** Independent blind screening: agreement and disagreements per screening phase (H8-4). */
  dual: (slug: string) => call<DualState>("GET", `/projects/${enc(slug)}/dual`),
  /** Settle a disagreement; ``by`` names the adjudicator, who may differ from the screener. */
  adjudicate: (
    slug: string,
    body: { by: string; stage: string; paper: string; decision: string; criterion: string; reason: string },
  ) => call<{ adjudication: ScreeningRecord }>("POST", `/projects/${enc(slug)}/dual/adjudications`, body),
  /** The synthesis plan, its approval and the certainty table (H8-6). */
  synthesisPlan: (slug: string) => call<SynthesisPlanView>("GET", `/projects/${enc(slug)}/synthesis-plan`),
  /** Draft the next plan version with the agent, as a job. */
  draftSynthesisPlan: (slug: string) =>
    call<{ job_id: string }>("POST", `/projects/${enc(slug)}/synthesis-plan/run`, {}),
  /** A person's edited plan, written as the next version. */
  saveSynthesisPlan: (slug: string, by: string, plan: SynthesisPlan) =>
    call<{ version: number }>("PUT", `/projects/${enc(slug)}/synthesis-plan`, { by, plan }),
  approveSynthesisPlan: (slug: string, by: string, version: number) =>
    call<{ approved: unknown }>("POST", `/projects/${enc(slug)}/synthesis-plan/approve`, { by, version }),
  /** Rate certainty per outcome with the agent, as a job. */
  rateCertainty: (slug: string) => call<{ job_id: string }>("POST", `/projects/${enc(slug)}/certainty/run`, {}),
  /** A person's overall level for one outcome; a null level clears the override. */
  overrideCertainty: (slug: string, by: string, outcome: string, level: CertaintyLevel | null, reason: string) =>
    call<{ version: number }>("POST", `/projects/${enc(slug)}/certainty/override`, { by, outcome, level, reason }),
  /** Registration, funding and competing interests (PRISMA 2020 items 24a, 25, 26; H8-13). */
  reporting: (slug: string) => call<ReportingDetails>("GET", `/projects/${enc(slug)}/reporting`),
  /** Replace the three details; null or blank text clears one. */
  saveReporting: (slug: string, by: string, details: ReportingDetails) =>
    call<ReportingDetails>("PUT", `/projects/${enc(slug)}/reporting`, { by, ...details }),
};
