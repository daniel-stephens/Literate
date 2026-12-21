// Screen 2 (SPEC §3.9): the project chat.
// At scoping it sits beside the protocol and a message is the scoping run: the agent drafts the
// protocol, which the stage view then shows for approval. Elsewhere it is a widget in the corner
// that answers and may propose a command; it never runs it.
import { useEffect, useRef, useState } from "react";
import { RUNTIME_LABEL, useReviewConfig } from "./reviewConfig";
import { stageOf } from "./stages";
import { api, type ApiError, type Attachment, type ChatMessage, type ProposedAction, type Status } from "./api";
import { useProjectEvents } from "./events";

const POLL_MS = 1000;
const POLL_FAILURES = 5; // consecutive failed polls before the job is given up on

/** `viewing` is the stage shown beside the chat; null means the project's current stage. `person`
 * is who attaches documents (the chat itself needs no name). */
export default function ChatPanel({
  slug,
  viewing = null,
  person = "",
}: {
  slug: string;
  viewing?: string | null;
  person?: string;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [proposed, setProposed] = useState<ProposedAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [place, setPlace] = useState<{ checkpoint: string; status: Status } | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [exploring, setExploring] = useState(false); // the job running is an explore, not a draft
  const [revising, setRevising] = useState(false); // the job running revises a draft awaiting review
  const [ready, setReady] = useState(false); // the interview says it has enough to draft
  const [pending, setPending] = useState(false); // the agent restated the answer and waits for a yes
  const [correcting, setCorrecting] = useState(false); // "Not quite": the message box asks what to change
  // an earlier answer being changed: its time (which names it to the server) and the new wording
  const [editing, setEditing] = useState<{ time: string; text: string } | null>(null);
  const [open, setOpen] = useState(false);
  const [seen, setSeen] = useState(0); // messages already read while the widget was open
  const list = useRef<HTMLOListElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const [attached, setAttached] = useState<Attachment[]>([]);
  const [attaching, setAttaching] = useState(false);
  const named = person.trim() !== "";
  const agent = useReviewConfig(slug).config;
  const loadedOnce = useRef(false);
  const showingNow = useRef(false);

  // docked beside the Scoping page whenever it is shown, unless the person minimized it: then it is
  // the corner button and pop-up it is on the other pages, and the page takes the full width
  const [minimized, setMinimized] = useState(() => readMinimized());
  const shown = viewing ?? (place ? stageOf(place.checkpoint) : null);
  const canDock = place !== null && shown === "scoping";
  const docked = canDock && !minimized;
  const scoping =
    place?.checkpoint === "scoping" && place.status !== "awaiting_review" && place.status !== "approved";
  // a draft awaiting review: a message asks for changes, and the agent drafts the next version
  const revisable = place?.checkpoint === "scoping" && place.status === "awaiting_review";
  const busy = sending || jobId !== null; // a turn or a run is under way: nothing else starts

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

  // a scoping chat that has not started opens with the agent's first question; the server posts it
  // at most once, so asking on every visit to a fresh scoping is safe
  const openAsked = useRef(false);
  useEffect(() => {
    if (openAsked.current || place?.checkpoint !== "scoping" || place.status !== "not_started") return;
    openAsked.current = true;
    api
      .openInterview(slug)
      .then((answer) => {
        if (answer.opened) setRevision((n) => n + 1);
      })
      .catch((err: Error) => setError(`The chat could not start: ${err.message}`));
  }, [slug, place]);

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
          setRevising(false);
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
  }, [showing, messages.length, jobId, pending]); // the Yes / Not quite buttons arrive after the messages

  // the person's own documents, shown and attached where scoping happens
  useEffect(() => {
    if (!docked) return;
    let current = true;
    api
      .attachments(slug)
      .then((data) => {
        if (current) setAttached(Array.isArray(data?.attachments) ? data.attachments : []);
      })
      .catch((err: ApiError) => {
        // a server from before attachments has no such route: nothing is attached
        if (current && err.status !== 404 && err.status !== 405) setError(err.message);
      });
    return () => {
      current = false;
    };
  }, [slug, docked]);

  // whether the interview has enough to draft, so Draft the protocol can lead
  useEffect(() => {
    if (!scoping) return;
    let current = true;
    api
      .understanding(slug)
      .then((data) => {
        if (!current) return;
        setReady(data?.ready === true);
        setPending(data?.pending === true);
      })
      .catch(() => {
        if (!current) return;
        setReady(false); // an older server without the interview: no hint
        setPending(false);
      });
    return () => {
      current = false;
    };
  }, [slug, scoping, revision]);

  async function attach(files: File[]) {
    if (files.length === 0) return;
    setAttaching(true);
    setError(null);
    const refused: string[] = [];
    for (const file of files) {
      try {
        const added = await api.attach(slug, person.trim(), file);
        setAttached((current) => [...current.filter((a) => a.name !== added.name), added].sort(byName));
      } catch (err) {
        refused.push((err as Error).message);
      }
    }
    if (refused.length > 0) setError(`Not attached: ${refused.join("; ")}`);
    setAttaching(false);
  }

  async function detach(name: string) {
    setError(null);
    try {
      await api.detach(slug, person.trim(), name);
      setAttached((current) => current.filter((a) => a.name !== name));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  /** Yes to the agent's restatement: the question it held comes next. */
  async function confirm() {
    if (sending) return;
    setSending(true);
    setError(null);
    try {
      await api.confirmAnswer(slug);
      setPending(false);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
      setRevision((n) => n + 1);
    }
  }

  /** Change an earlier answer: it shows the new wording, and the agent replies to the change. */
  async function saveEdit() {
    if (editing === null || sending || editing.text.trim() === "") return;
    const { time, text: changed } = editing;
    setSending(true);
    setError(null);
    setEditing(null);
    try {
      const reply = await api.talk(slug, changed.trim(), time);
      setReady(reply.ok && reply.ready);
      setPending(reply.ok && !!reply.pending);
      if (!reply.ok) setError(`The scoping agent could not answer: ${reply.reason}`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
      setRevision((n) => n + 1);
    }
  }

  function close() {
    setOpen(false);
    setSeen(messages.length);
  }

  async function send(event?: React.FormEvent) {
    event?.preventDefault();
    if (sending || jobId !== null || text.trim() === "") return;
    if (revisable && !named) {
      setError("Enter your name above to ask for changes to the draft.");
      return;
    }
    const message = text;
    setSending(true);
    setProposed(null);
    setError(null);
    try {
      if (scoping) {
        // the interview: the agent asks what it needs and drafts only when asked
        setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
        setText("");
        const reply = await api.talk(slug, message);
        setReady(reply.ok && reply.ready);
        setPending(reply.ok && !!reply.pending);
        setCorrecting(false);
        if (!reply.ok) setError(`The scoping agent could not answer: ${reply.reason}`);
        setRevision((n) => n + 1);
      } else if (revisable) {
        setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
        setText("");
        setRevising(true);
        setJobId((await api.revise(slug, person.trim(), message)).job_id);
      } else {
        const reply = await api.chat(slug, message);
        setText("");
        setProposed(reply.proposed);
        setError(reply.ok ? null : `The chat agent could not answer: ${reply.reason}`);
        setRevision((n) => n + 1);
      }
    } catch (err) {
      // nothing was recorded: give the text back and show the chat as the server has it
      setRevising(false);
      setText(message);
      setRevision((n) => n + 1);
      setError((err as Error).message);
    } finally {
      setSending(false);
    }
  }

  /** Start the draft from the conversation so far; a message in the box goes with it. */
  async function draft() {
    if (sending || jobId !== null) return;
    const message = text.trim();
    setSending(true);
    setProposed(null);
    setError(null);
    try {
      if (message) setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
      setText("");
      setJobId((await api.runScoping(slug, message)).job_id);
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
    ? "Tell the agent about your review. It asks what it needs, then drafts the protocol when you say so."
    : revisable
      ? "Ask for changes and the agent revises the draft. Approve it on the left when it is right."
      : place?.checkpoint === "scoping"
        ? "The protocol is approved."
        : "Ask anything. You run any suggestion.";

  if (place === null && error === null) return null; // docked or widget is not known yet
  if (shown === "project") return null; // a review not yet at Scoping has only Start scoping: no chat there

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
        <span className="chat-head-actions">
          {docked && (
            <button
              type="button"
              className="secondary small"
              title="Hide the chat to give the page the full width; the Chat button brings it back"
              onClick={() => {
                setMinimized(true);
                saveMinimized(true);
                setOpen(false);
              }}
            >
              Minimize
            </button>
          )}
          {!docked && canDock && (
            <button
              type="button"
              className="secondary small"
              title="Put the chat back beside the page"
              onClick={() => {
                setMinimized(false);
                saveMinimized(false);
              }}
            >
              Dock
            </button>
          )}
          {!docked && (
            <button type="button" className="icon" aria-label="Close chat" onClick={close}>
              ×
            </button>
          )}
        </span>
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
        {messages.map((m, i) => {
          // short messages from the same speaker read as one run: the name shows once, on the first
          const follows = i > 0 && messages[i - 1].role === m.role;
          // the person's own answers in the interview can be changed; the conversation goes on
          const editable = scoping && !busy && editing === null && isAnswer(m);
          const beingEdited = editing !== null && m.role === "user" && editing.time === m.time;
          // the agent restated the last answer: the person says yes, or corrects it
          const asking = pending && i === messages.length - 1 && m.role === "agent" && !busy;
          // the agent has enough: the draft can start from right here
          const offering = scoping && ready && !pending && i === messages.length - 1 && m.role === "agent" && !busy;
          return (
            <li key={i} className={`message ${m.role}${follows ? " follows" : ""}`}>
              {!follows && (
                <span className="who" title={m.time ? new Date(m.time).toLocaleString() : undefined}>
                  {ROLE_LABEL[m.role]}
                </span>
              )}
              {m.quote && (
                <blockquote className="said">
                  <cite>You said</cite>“{m.quote}”
                </blockquote>
              )}
              {beingEdited ? (
                <form
                  className="edit-answer"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void saveEdit();
                  }}
                >
                  <textarea
                    aria-label="Change your answer"
                    value={editing.text}
                    autoFocus
                    onChange={(e) => setEditing({ ...editing, text: e.target.value })}
                  />
                  <span className="hint">The agent sees the change and carries on from here.</span>
                  <span className="edit-actions">
                    <button type="button" className="secondary small" onClick={() => setEditing(null)}>
                      Cancel
                    </button>
                    <button type="submit" className="small" disabled={editing.text.trim() === ""}>
                      Save
                    </button>
                  </span>
                </form>
              ) : (
                <p title={follows && m.time ? new Date(m.time).toLocaleString() : undefined}>{m.text}</p>
              )}
              {!beingEdited && (m.edited_from || editable) && (
                <span className="answer-tools">
                  {m.edited_from && (
                    <span className="edited" title={`First answer: ${m.edited_from}`}>
                      edited
                    </span>
                  )}
                  {editable && (
                    <button type="button" className="link" onClick={() => setEditing({ time: m.time, text: m.text })}>
                      Edit
                    </button>
                  )}
                </span>
              )}
              {(m.why || m.example) && (
                <div className="question-note">
                  {m.why && (
                    <p>
                      <strong>Why I ask:</strong> {m.why}
                    </p>
                  )}
                  {m.example && (
                    <p>
                      <strong>For example:</strong> “{m.example}”
                    </p>
                  )}
                </div>
              )}
              {offering && (
                <span className="confirm-actions">
                  <button type="button" className="small" onClick={() => void draft()}>
                    Draft the protocol now
                  </button>
                </span>
              )}
              {asking && (
                <span className="confirm-actions" role="group" aria-label="Did the agent get it right?">
                  <button type="button" className="small" onClick={() => void confirm()}>
                    Yes, that&apos;s right
                  </button>
                  <button
                    type="button"
                    className="secondary small"
                    onClick={() => {
                      setCorrecting(true);
                      box.current?.focus();
                    }}
                  >
                    Not quite
                  </button>
                </span>
              )}
            </li>
          );
        })}
        {(jobId !== null || (sending && scoping)) && (
          <li className="message agent typing">
            <span className="who">Literate</span>
            <p data-testid="running">
              <span className="dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              {jobId === null
                ? "Thinking…"
                : exploring
                  ? "Exploring directions…"
                  : revising
                    ? "Revising the draft…"
                    : "Drafting the protocol…"}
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
      {docked && <AttachedList attached={attached} named={named} onDetach={(name) => void detach(name)} />}
      <form onSubmit={(e) => void send(e)}>
        <textarea
          aria-label="Message"
          className="message-input"
          ref={box}
          placeholder={
            scoping && correcting
              ? "Say what the agent got wrong, about this answer or any earlier one"
              : scoping
                ? "Say what this review should cover, or answer the agent"
                : revisable
                  ? "What should change in the draft?"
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
            {docked && (
              <>
                <input
                  ref={picker}
                  type="file"
                  multiple
                  hidden
                  accept={ATTACH_TYPES}
                  aria-label="Documents to attach"
                  onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = ""; // the same file can be chosen again
                    void attach(files);
                  }}
                />
                <button
                  type="button"
                  className="secondary attach"
                  aria-label="Attach documents"
                  disabled={!named || attaching}
                  title={
                    named
                      ? "Attach your own documents (PDF, Word, .txt, .md): the agent reads them when it drafts, chats or explores"
                      : "Enter your name above to attach documents"
                  }
                  onClick={() => picker.current?.click()}
                >
                  {attaching ? "Attaching…" : <PaperclipIcon />}
                </button>
              </>
            )}
            {place?.checkpoint === "scoping" && (
              <button
                type="button"
                className="secondary"
                disabled={sending || jobId !== null}
                title="Not sure yet? Get a few directions the review could take, each with its question, what it would cover and who it helps"
                onClick={() => void explore()}
              >
                {jobId !== null && exploring ? "Exploring…" : "Explore"}
              </button>
            )}
            {scoping && !revising && (
              <button
                type="button"
                className={ready ? undefined : "secondary"}
                disabled={sending || jobId !== null}
                title={
                  ready
                    ? "The agent has what it needs: draft the protocol from this conversation"
                    : "Draft now from what you have said so far; the agent can ask more later"
                }
                onClick={() => void draft()}
              >
                {jobId !== null && !exploring ? "Drafting…" : "Draft the protocol"}
              </button>
            )}
            <button
              type="submit"
              className={scoping && ready ? "secondary" : undefined}
              disabled={sending || jobId !== null || text.trim() === "" || (revisable && !named)}
              title={revisable && !named ? "Enter your name above to ask for changes" : undefined}
            >
              {sending
                ? "Waiting for the reply…"
                : revising
                  ? "Revising…"
                  : revisable
                    ? "Ask for changes"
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

const MINIMIZED_KEY = "literate.chat.minimized";

/** Whether the person minimized the chat beside the Scoping page, in this browser. */
function readMinimized(): boolean {
  try {
    return localStorage.getItem(MINIMIZED_KEY) === "true";
  } catch {
    return false;
  }
}

function saveMinimized(minimized: boolean) {
  try {
    if (minimized) localStorage.setItem(MINIMIZED_KEY, "true");
    else localStorage.removeItem(MINIMIZED_KEY);
  } catch {
    // storage unavailable: it stays minimized until the page reloads
  }
}

/** One of the person's answers in the scoping interview: not their yes, not a note about a change. */
function isAnswer(m: ChatMessage): boolean {
  return (
    m.role === "user" &&
    m.stage === "scoping" &&
    m.time !== "" &&
    m.text !== "Yes, that's right." &&
    !m.text.startsWith("I changed an earlier answer to:")
  );
}

const EXAMPLES = [
  "How are LLMs evaluated on whole books? Peer-reviewed, 2020 onward, English only.",
  "Interventions that reduce burnout in nurses, any country, since 2015.",
  "Methods for detecting misinformation on social media: map what exists.",
];

const ATTACH_TYPES = ".pdf,.docx,.txt,.md";

const byName = (a: Attachment, b: Attachment) => a.name.localeCompare(b.name);

/** The attached documents as chips, each with its size and a remove button. */
function AttachedList({
  attached,
  named,
  onDetach,
}: {
  attached: Attachment[];
  named: boolean;
  onDetach: (name: string) => void;
}) {
  if (attached.length === 0) return null;
  return (
    <ul className="attached" aria-label="Attached documents">
      {attached.map((a) => (
        <li key={a.name} className="attachment">
          <span className="attachment-name" title={`${a.name}: ${a.chars.toLocaleString()} characters the agent reads`}>
            {a.name}
          </span>
          <span className="attachment-size">{a.chars >= 1000 ? `${Math.round(a.chars / 1000)}k chars` : `${a.chars} chars`}</span>
          <button
            type="button"
            className="icon"
            aria-label={`Remove ${a.name}`}
            disabled={!named}
            title={named ? "The agent stops reading it; a copy is kept in the review's record" : "Enter your name above"}
            onClick={() => onDetach(a.name)}
          >
            ×
          </button>
        </li>
      ))}
    </ul>
  );
}

function PaperclipIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
    </svg>
  );
}
