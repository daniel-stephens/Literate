// The app shell: the person's id, the project picker, and the stage view of the chosen project.
// No router or state library (AGENTS §4): the chosen project is the URL hash.
import { useEffect, useState } from "react";
import { api } from "./api";
import ChatPanel from "./ChatPanel";
import StageView from "./StageView";

export const PERSON_KEY = "literate.person";

function currentSlug(): string {
  try {
    return decodeURIComponent(window.location.hash.replace(/^#\/?/, ""));
  } catch {
    return ""; // a malformed hash (e.g. "#%") shows the project picker
  }
}

function showProject(slug: string) {
  window.location.hash = encodeURIComponent(slug);
}

export default function App() {
  const [person, setPerson] = useState(() => localStorage.getItem(PERSON_KEY) ?? "");
  const [slug, setSlug] = useState(currentSlug);
  const [projects, setProjects] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onHash = () => setSlug(currentSlug());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    api
      .listProjects()
      .then((data) => setProjects(data.projects))
      .catch((err: Error) => setError(err.message));
  }, [slug]);

  function rememberPerson(value: string) {
    setPerson(value);
    localStorage.setItem(PERSON_KEY, value);
  }

  return (
    <>
      <header>
        <strong>LITERATE</strong>
        <label>
          Project{" "}
          <select
            value={slug}
            onChange={(e) => {
              showProject(e.target.value);
              setSlug(e.target.value);
            }}
          >
            <option value="">—</option>
            {projects.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        <label>
          You{" "}
          <input
            aria-label="Your name"
            placeholder="your id, e.g. dana"
            value={person}
            onChange={(e) => rememberPerson(e.target.value)}
          />
        </label>
      </header>
      {error && <p className="error">{error}</p>}
      {slug ? (
        <div className="layout">
          <StageView key={slug} slug={slug} person={person} />
          <ChatPanel key={`chat-${slug}`} slug={slug} />
        </div>
      ) : (
        <NewProject
          onCreated={(created) => {
            showProject(created);
            setSlug(created);
          }}
        />
      )}
    </>
  );
}

function NewProject({ onCreated }: { onCreated: (slug: string) => void }) {
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [type, setType] = useState("scoping");
  const [error, setError] = useState<string | null>(null);

  async function create(event: React.FormEvent) {
    event.preventDefault();
    try {
      await api.createProject(slug, name, type);
      onCreated(slug);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <main>
      <h1>New review</h1>
      <form onSubmit={(e) => void create(e)}>
        <p>
          <label>
            Folder name <input value={slug} onChange={(e) => setSlug(e.target.value)} />
          </label>
        </p>
        <p>
          <label>
            Name <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
        </p>
        <p>
          <label>
            Review type{" "}
            <select value={type} onChange={(e) => setType(e.target.value)}>
              <option value="scoping">scoping</option>
              <option value="systematic">systematic</option>
              <option value="rapid">rapid</option>
            </select>
          </label>
        </p>
        <button type="submit">Create</button>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </form>
    </main>
  );
}
