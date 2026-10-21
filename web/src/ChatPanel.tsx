// Screen 2 (SPEC §3.9): the project chat.
// At scoping it sits beside the protocol and a message is the scoping run: the agent drafts the
// protocol, which the stage view then shows for approval. Elsewhere it is a widget in the corner
// that answers and may propose a command; it never runs it.
import { useEffect, useRef, useState } from "react";
import { RUNTIME_LABEL, useReviewConfig } from "./reviewConfig";
import { stageOf } from "./stages";
import { api, type ChatMessage, type ProposedAction, type Status } from "./api";
import { useProjectEvents } from "./events";

const POLL_MS = 1000;
const POLL_FAILURES = 5; // consecutive failed polls before the job is given up on

/** `viewing` is the stage shown beside the chat; null means the project's current stage. */
export default function ChatPanel({ slug, viewing = null }: { slug: string; viewing?: string | null }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [proposed, setProposed] = useState<ProposedAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [place, setPlace] = useState<{ checkpoint: string; status: Status } | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [exploring, setExploring] = useState(false); // the job running is an explore, not a draft
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState(0); // messages already read while the widget was open
  const list = useRef<HTMLOListElement>(null);
  const agent = useReviewConfig(slug).config;
  const loadedOnce = useRef(false);
  const showingNow = useRef(false);

  // docked beside the Scoping page whenever it is shown: before, during and after scoping
  const shown = viewing ?? (place ? stageOf(place.checkpoint) : null);
  const docked = place !== null && shown === "scoping";
  const scoping =
    place?.checkpoint === "scoping" && place.status !== "awaiting_review" && place.status !== "approved";

  useEffect(() => {
    let current = true;
    api
      .status(slug)
      .then((loaded) => {
        if (current) setPlace({ checkpoint: loaded.checkpoint, status: loaded.status });
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    api
      .chatHistory(slug)
      .then((data) => {
        if (!current) return;
        setMessages(data.messages);
        // history from before the page opened, or read while showing, is not new
        if (!loadedOnce.current || showingNow.current) setSeen(data.messages.length);
        loadedOnce.current = true;
      })
      .catch((err: Error) => {
        if (current) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, revision]);

  // agent.run is the last thing a chat turn records, so the reply is there when it arrives;
  // "open" covers anything recorded before the stream started
  useProjectEvents(slug, (kind) => {
    if (kind === "agent.run" || kind === "open" || kind.startsWith("stage.")) setRevision((n) => n + 1);
  });

  useEffect(() => {
    if (jobId === null) return;
    let failures = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    // one poll at a time: the next is scheduled only when the previous answer is in
    const poll = () => {
      api
        .job(slug, jobId)
        .then((job) => {
          failures = 0;
          if (stopped) return;
          if (job.state === "running") {
            timer = setTimeout(poll, POLL_MS);
            return;
          }
          setJobId(null);
          setExploring(false);
          const result = job.result;
          if (job.state === "failed") setError(job.error ?? "the run failed");
          else if (result && !result.ok)
            setError(`${exploring ? "Exploring directions" : "The scoping agent"} failed: ${result.reason}`);
          else setError(null);
          setRevision((n) => n + 1);
        })
        .catch((err: Error) => {
          if (stopped) return;
          failures += 1; // a network blip must not lose track of a run that is still going
          if (failures < POLL_FAILURES) {
            timer = setTimeout(poll, POLL_MS);
            return;
          }
          setJobId(null);
          setError(`Lost track of the run: ${err.message}`);
        });
    };
    timer = setTimeout(poll, POLL_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [slug, jobId, exploring]);

  const showing = docked || open;
  useEffect(() => {
    showingNow.current = showing;
    const empty = messages.length === 0 && jobId === null; // the welcome reads from the top
    if (showing && list.current && !empty) list.current.scrollTop = list.current.scrollHeight;
  }, [showing, messages.length, jobId]);

  function close() {
    setOpen(false);
    setSeen(messages.length);
  }

  async function send(event?: React.FormEvent) {
    event?.preventDefault();
    if (sending || jobId !== null || text.trim() === "") return;
    const message = text;
    setSending(true);
    setProposed(null);
    setError(null);
    try {
      if (scoping) {
        setMessages((current) => [
          ...current,
          { role: "user", text: message, stage: "scoping", time: "" },
        ]);
        setText("");
        setJobId((await api.runScoping(slug, message)).job_id);
      } else {
        const reply = await api.chat(slug, message);
        setText("");
        setProposed(reply.proposed);
        setError(reply.ok ? null : `The chat agent could not answer: ${reply.reason}`);
        setRevision((n) => n + 1);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  }

  /** Ask for directions instead of a draft: the message, if any, says what interests the person. */
  async function explore() {
    if (sending || jobId !== null) return;
    const message = text.trim();
    setSending(true);
    setProposed(null);
    setError(null);
    try {
      if (message) setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
      setText("");
      setExploring(true);
      setJobId((await api.explore(slug, message)).job_id);
    } catch (err) {
      setExploring(false);
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  }

  const lead = scoping
    ? "This conversation drafts the protocol."
    : place?.checkpoint === "scoping"
      ? "The protocol is ready for you to approve."
      : "Ask anything. You run any suggestion.";

  if (place === null && error === null) return null; // docked or widget is not known yet

  const unread = showing ? 0 : messages.slice(seen).filter((m) => m.role !== "user").length;
  if (!docked && !open) {
    return (
      <button
        type="button"
        className="chat-launcher"
        aria-label={unread > 0 ? `Open chat, ${unread} new` : "Open chat"}
        aria-expanded={false}
        onClick={() => setOpen(true)}
      >
        <ChatIcon />
        <span>Chat</span>
        {unread > 0 && <span className="badge">{unread}</span>}
      </button>
    );
  }

  return (
    <aside
      className={docked ? "chat docked" : "chat widget"}
      aria-label="Project chat"
      onKeyDown={(e) => {
        if (!docked && e.key === "Escape") close();
      }}
    >
      <header className="chat-head">
        <div>
          <h2>Chat</h2>
          <p className="lead">{lead}</p>
        </div>
        {!docked && (
          <button type="button" className="icon" aria-label="Close chat" onClick={close}>
            ×
          </button>
        )}
      </header>
      <ol className="messages" ref={list}>
        {messages.length === 0 && jobId === null && (
          <li className="message empty">
            {scoping ? (
              <>
                <span className="hello">
                  Tell me what this review should cover: the question, the kinds of papers, and any limits
                  such as years or language. I&apos;ll draft a protocol for you to approve.
                </span>
                <span className="hint">Start from an example, or write your own.</span>
                <span className="examples" aria-label="Examples">
                  {EXAMPLES.map((example) => (
                    <button key={example} type="button" className="example" onClick={() => setText(example)}>
                      {example}
                    </button>
                  ))}
                </span>
              </>
            ) : (
              "No messages yet. Ask where the review is, or what to do next."
            )}
          </li>
        )}
        {messages.map((m, i) => (
          <li key={i} className={`message ${m.role}`}>
            <span className="who" title={m.time ? new Date(m.time).toLocaleString() : undefined}>
              {ROLE_LABEL[m.role]}
            </span>
            <p>{m.text}</p>
          </li>
        ))}
        {jobId !== null && (
          <li className="message agent typing">
            <span className="who">Literate</span>
            <p data-testid="running">
              <span className="dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              {exploring ? "Exploring directions…" : "Drafting the protocol…"}
            </p>
          </li>
        )}
      </ol>
      {proposed && place?.checkpoint !== "scoping" && (
        <div className="proposed" data-testid="proposed">
          <p>Suggested command. Run it in a terminal if you agree.</p>
          <code>{proposed.command}</code>
          <button
            type="button"
            className="secondary small"
            onClick={() => void navigator.clipboard?.writeText(proposed.command)}
          >
            Copy
          </button>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <form onSubmit={(e) => void send(e)}>
        <textarea
          aria-label="Message"
          className="message-input"
          placeholder={
            scoping
              ? "Say what this review should cover"
              : "Ask about the brief, the protocol, or what to do next"
          }
          value={text}
          autoFocus={!docked}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void send();
            }
          }}
        />
        <div className="send-row">
          <span className="hint">
            {agent?.runtime || agent?.model
              ? `Agent: ${[agent.runtime ? (RUNTIME_LABEL[agent.runtime] ?? agent.runtime) : null, agent.model].filter(Boolean).join(" · ")}`
              : "Enter to send, Shift+Enter for a new line"}
          </span>
          <span className="send-buttons">
            {place?.checkpoint === "scoping" && (
              <button
                type="button"
                className="secondary"
                disabled={sending || jobId !== null}
                title="Not sure yet? Get a few directions to choose from, each with a quick search"
                onClick={() => void explore()}
              >
                {jobId !== null && exploring ? "Exploring…" : "Explore"}
              </button>
            )}
            <button type="submit" disabled={sending || jobId !== null || text.trim() === ""}>
              {jobId !== null && !exploring
                ? "Drafting the protocol…"
                : sending && scoping
                  ? "Drafting the protocol…"
                  : sending
                    ? "Waiting for the reply…"
                    : "Send"}
            </button>
          </span>
        </div>
      </form>
    </aside>
  );
}

function ChatIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" />
    </svg>
  );
}

const ROLE_LABEL = { user: "You", agent: "Literate", system: "Notice" };

const EXAMPLES = [
  "How are LLMs evaluated on whole books? Peer-reviewed, 2020 onward, English only.",
  "Interventions that reduce burnout in nurses, any country, since 2015.",
  "Methods for detecting misinformation on social media: map what exists.",
];
