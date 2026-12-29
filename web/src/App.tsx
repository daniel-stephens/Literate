// The app shell: who is logged in, the reviews, and the stage view of the chosen one. The person
// who acts is the logged-in account (H12-3): the server records the session's user as `by`.
// The page shown is the route of the address (`routes.ts`, H14-1b): `/` the reviews,
// `/reviews/<slug>` a review, `/reviews/<slug>/<stage>` one of its stages.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { CanWrite, type Role } from "./access";
import { api, type ProjectStatus } from "./api";
import AccountMenu from "./components/AccountMenu";
import Attempts, { AttemptOf, familyOrder } from "./features/project/Attempts";
import ChatPanel from "./features/chat/ChatPanel";
import { RunHeldFor } from "./RunHeldFor";
import { DataUseLink } from "./DataUse";
import FeedbackButton from "./Feedback";
import ChangePasswordButton from "./ChangePassword";
import ModelConnectionsButton from "./features/project/ModelConnections";
import { legacyHashRoute, linkProps, navigate, parseRoute, useRoute, type Route } from "./routes";
import type { Session } from "./SignIn";
import { onDemand } from "./components/onDemand";
import type { PaperOnScreen } from "./reviewView";
import StageView from "./StageView";
import { positionIn, stagesFor, summary, spentLabel } from "./stages";
import "./phone.css";

// the protocol page is looked at now and then: its code loads when it is opened (H14-3a)
const ProtocolPage = onDemand(() => import("./features/scoping/ProtocolPage"));

/** The review an old link names (`/#demo`, from before the routes), when the address is one:
 * only the home page's hash is. A malformed hash (`/#%`) names none and shows the home page. */
function oldLink(): Route | null {
  return parseRoute(window.location.pathname).name === "home" ? legacyHashRoute(window.location.hash) : null;
}

/** Whether the address is the review `slug`'s, at any stage. */
function showing(slug: string): boolean {
  const now = parseRoute(window.location.pathname);
  return now.name === "review" && now.slug === slug;
}

const HOME: Route = { name: "home" };

/** Go to a review, or with no slug to the home page. */
function open(slug: string) {
  navigate(slug ? { name: "review", slug, stage: null } : HOME);
}

export default function App({ session }: { session?: Session }) {
  const person = session?.account.username ?? "";
  const address = useRoute();
  // an old link shows its review at once; the effect below then rewrites the address
  const route = (address.name === "home" ? oldLink() : null) ?? address;
  const slug = route.name === "review" || route.name === "protocol" ? route.slug : "";
  const viewing = route.name === "review" ? route.stage : null; // null: the stage the review is at
  const [projects, setProjects] = useState<string[] | null>(null);
  const [attemptOf, setAttemptOf] = useState<Record<string, string>>({});
  const [statuses, setStatuses] = useState<Record<string, ProjectStatus | null>>({});
  const [error, setError] = useState<string | null>(null);
  const [paper, setPaper] = useState<PaperOnScreen | null>(null); // on show in the Review workspace
  const [role, setRole] = useState<{ slug: string; role: Role | undefined } | null>(null);

  useEffect(() => {
    // in the same history entry, so Back does not return to the old link
    const redirect = () => {
      const old = oldLink();
      if (old) navigate(old, { replace: true });
    };
    redirect();
    window.addEventListener("hashchange", redirect);
    return () => window.removeEventListener("hashchange", redirect);
  }, []);

  // A stage view may ask after the person has left its review (an approval answered late): only
  // the review in the address may change the address.
  const onView = useCallback((stage: string) => showing(slug) && navigate({ name: "review", slug, stage }), [slug]);
  const onStray = useCallback(
    () => showing(slug) && navigate({ name: "review", slug, stage: null }, { replace: true }),
    [slug],
  );

  useEffect(() => {
    let current = true;
    api
      .listProjects()
      .then(async (data) => {
        if (!current) return;
        setProjects(data.projects);
        setAttemptOf(data.attempt_of ?? {});
        setError(null);
        const loaded = await Promise.all(
          data.projects.map(async (project) => {
            try {
              const found = await api.status(project);
              return [project, typeof found?.name === "string" ? found : null] as const;
            } catch {
              return [project, null] as const; // the card still opens; it just says less
            }
          }),
        );
        if (current) setStatuses(Object.fromEntries(loaded));
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug]);

  const title = slug ? (statuses[slug]?.name ?? slug) : null;

  return (
    <div className="app">
      <header>
        <nav className="crumbs" aria-label="Where you are">
          <a className="brand" {...linkProps(HOME)}>
            <span className="logo" aria-hidden="true">
              L
            </span>
            <span className="brand-name">Literate</span>
          </a>
          {slug && (
            <div className="review-name">
              <a className="back" {...linkProps(HOME)}>
                All reviews
              </a>
              {/* styled as the title; the stage's title is the page's h1 (decisions/667.md) */}
              <span className="name">
                <span aria-current="page">{title}</span>
                <Attempts slug={slug} person={person} statuses={statuses} role={role?.slug === slug ? role.role : undefined} onOpen={open} />
              </span>
            </div>
          )}
        </nav>
        {session ? (
          <AccountMenu username={person}>
            <DataUseLink project={slug} />
            <FeedbackButton project={slug} />
            <ModelConnectionsButton />
            <ChangePasswordButton />
            {session.account.admin && <a href="/admin/">Admin</a>}
            <button type="button" onClick={session.logOut}>
              Log out
            </button>
          </AccountMenu>
        ) : (
          <DataUseLink project={slug} />
        )}
      </header>
      {error && (
        <p className="error banner" role="alert">
          {error}
        </p>
      )}
      {route.name === "not-found" ? (
        <main className="not-found">
          <h1>Page not found</h1>
          <p>
            There is no page at <code>{route.path}</code>. The address may be mistyped, or the page may have moved.
          </p>
          <p>
            <a {...linkProps(HOME)}>All reviews</a>
          </p>
        </main>
      ) : route.name === "protocol" ? (
        <ProtocolPage key={slug} slug={slug} />
      ) : slug ? (
        <div className="workspace">
          <StageView
            key={slug}
            slug={slug}
            person={person}
            view={viewing}
            onView={onView}
            onStray={onStray}
            onPaper={setPaper}
            onRole={(found) => setRole((old) => (old?.slug === slug && old.role === found ? old : { slug, role: found }))}
          />
          <CanWrite.Provider value={!(role?.slug === slug && role.role === "read-only")}>
            <RunHeldFor slug={slug} role={role?.slug === slug ? role.role : undefined}>
              <ChatPanel key={`chat-${slug}`} slug={slug} viewing={viewing} person={person} paper={paper} />
            </RunHeldFor>
          </CanWrite.Provider>
        </div>
      ) : (
        <Home projects={projects} attemptOf={attemptOf} statuses={statuses} person={person} onCreated={open} />
      )}
    </div>
  );
}

/** A folder id from a title: "LLM evaluation" becomes "llm-evaluation". */
function projectIdFromTitle(title: string): string {
  return title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64)
    .replace(/-+$/g, "");
}

function Home({
  projects,
  attemptOf,
  statuses,
  person,
  onCreated,
}: {
  projects: string[] | null;
  attemptOf: Record<string, string>;
  statuses: Record<string, ProjectStatus | null>;
  person: string;
  onCreated: (slug: string) => void;
}) {
  const greeted = person.trim().split("@")[0]; // an email address as the username: its name part
  const waiting = (projects ?? []).filter((p) => statuses[p]?.status === "awaiting_review").length;
  return (
    <main className="home">
      <header className="home-head">
        <h1>{greeted ? `Welcome back, ${greeted}` : "Your reviews"}</h1>
        <p className="lead">
          {projects === null
            ? "Loading your reviews…"
            : projects.length === 0
              ? "Start your first review. Literate drafts each step and waits for you to approve it."
              : waiting > 0
                ? `${waiting} ${waiting === 1 ? "review is" : "reviews are"} waiting for you.`
                : "Nothing is waiting for you right now."}
        </p>
      </header>
      <section className="reviews">
        <h2>All reviews</h2>
        {projects !== null && projects.length === 0 ? (
          <div className="how">
            <p className="quiet">No previous projects.</p>
            <ol>
              <li>
                <strong>Describe it.</strong> Tell the agent in the chat what the review should cover.
              </li>
              <li>
                <strong>Approve the protocol.</strong> The agent drafts the questions and criteria; you approve,
                edit or send it back.
              </li>
              <li>
                <strong>Gather, filter, review, write.</strong> Every step is drafted by an agent and waits for
                you.
              </li>
            </ol>
          </div>
        ) : (
          <ul className="project-list">
            {familyOrder(projects ?? [], attemptOf).map(({ slug: project, depth }) => (
              <ProjectCard key={project} slug={project} depth={depth} statuses={statuses} />
            ))}
          </ul>
        )}
      </section>
      <NewReview onCreated={onCreated} />
    </main>
  );
}

function ProjectCard({
  slug,
  depth,
  statuses,
}: {
  slug: string;
  depth: number;
  statuses: Record<string, ProjectStatus | null>;
}) {
  const status = statuses[slug] ?? null;
  const of = status?.attempt_of ?? null;
  const title = status?.name && status.name !== slug ? status.name : slug;
  const rail = stagesFor(status?.checkpoints);
  const here = status ? positionIn(rail, status.checkpoint) : -1;
  const waiting = status?.status === "awaiting_review";
  return (
    <li className={depth > 0 ? `attempt-card depth-${Math.min(depth, 3)}` : undefined}>
      {/* a link, so a review opens in a new tab too */}
      <a
        className={`project-card${waiting ? " waiting" : ""}`}
        aria-label={title}
        aria-describedby={`about-${slug}`}
        {...linkProps({ name: "review", slug, stage: null })}
      >
        <span className="card-top">
          <span className="card-title">{title}</span>
          {waiting && <span className="pill you">Waiting for you</span>}
        </span>
        {title !== slug && <span className="project-id">{slug}</span>}
        {of && <AttemptOf of={of} name={statuses[of.slug]?.name} />}
        <span id={`about-${slug}`} className="card-about">
          {status ? summary(status) : "Open to see where it is"}
        </span>
        {status && (
          <span className="mini-rail" aria-hidden="true">
            {rail.map((stage, index) => (
              <span
                key={stage.id}
                className={index < here ? "done" : index === here ? "current" : undefined}
                title={stage.label}
              />
            ))}
          </span>
        )}
        {status && (
          <span className="card-meta">
            <span>
              {status.review_type.charAt(0).toUpperCase() + status.review_type.slice(1)} review
            </span>
            <span>
              {status.papers} {status.papers === 1 ? "paper" : "papers"}
            </span>
            <span>{spentLabel(status.spent_usd)}</span>
          </span>
        )}
      </a>
    </li>
  );
}

function NewReview({ onCreated }: { onCreated: (slug: string) => void }) {
  const [slug, setSlug] = useState("");
  const [slugEdited, setSlugEdited] = useState(false);
  const [name, setName] = useState("");
  const [type, setType] = useState("scoping");
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  async function create(event: FormEvent) {
    event.preventDefault();
    setCreating(true);
    try {
      await api.createProject(slug, name, type);
      onCreated(slug);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCreating(false);
    }
  }

  return (
    <form className="sheet" onSubmit={(e) => void create(e)}>
      <h2>New review</h2>
      <p className="lede">
        Scoping comes first. The agent drafts the questions and the criteria, and you approve them before any
        search.
      </p>
      <label>
        Review title
        <input
          aria-label="Review title"
          value={name}
          placeholder="LLM evaluation"
          onChange={(e) => {
            const title = e.target.value;
            setName(title);
            if (!slugEdited) setSlug(projectIdFromTitle(title));
          }}
        />
        <span className="hint">The name shown at the top of the review. Spaces and capitals are fine.</span>
      </label>
      <label>
        Project id
        <input
          aria-label="Project id"
          value={slug}
          placeholder="llm-evaluation"
          onChange={(e) => {
            setSlugEdited(true);
            setSlug(e.target.value);
          }}
        />
        <span className="hint">
          The folder and the address for this review. Lowercase letters, numbers, and hyphens. Filled in from
          the title until you edit it.
        </span>
      </label>
      <fieldset className="types">
        <legend>Review type</legend>
        {REVIEW_TYPES.map((option) => (
          <label key={option.id} className={`type${type === option.id ? " chosen" : ""}`}>
            <input
              type="radio"
              name="review-type"
              value={option.id}
              checked={type === option.id}
              onChange={() => setType(option.id)}
            />
            <span>
              <strong>{option.label}</strong>
              <span className="hint">{option.text}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <button type="submit" disabled={creating}>
        {creating ? "Creating…" : "Create"}
      </button>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

const REVIEW_TYPES = [
  { id: "scoping", label: "Scoping", text: "Map what has been studied. Fully supported." },
  { id: "systematic", label: "Systematic", text: "Answer a focused question: blind screening at two steps, appraisal and certainty." },
  { id: "rapid", label: "Rapid", text: "A faster, lighter systematic review. Settings only for now." },
] as const;
