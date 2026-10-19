// Screen 2 (SPEC §3.9): the project chat, always visible. The chat agent answers and may propose a
// stage action; the panel shows the command for the person to run and never runs it itself.
import { useEffect, useState } from "react";
import { api, type ChatMessage, type ProposedAction } from "./api";
import { useProjectEvents } from "./events";

export default function ChatPanel({ slug }: { slug: string }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [proposed, setProposed] = useState<ProposedAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let current = true;
    api
      .chatHistory(slug)
      .then((data) => {
        if (current) setMessages(data.messages);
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
    if (kind === "agent.run" || kind === "open") setRevision((n) => n + 1);
  });

  async function send(event: React.FormEvent) {
    event.preventDefault();
    setSending(true);
    setProposed(null);
    try {
      const reply = await api.chat(slug, text);
      setText("");
      setProposed(reply.proposed);
      setError(reply.ok ? null : `The chat agent could not answer: ${reply.reason}`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSending(false);
      setRevision((n) => n + 1);
    }
  }

  return (
    <aside className="chat" aria-label="Project chat">
      <h2>Chat</h2>
      <ol className="messages">
        {messages.map((m, i) => (
          <li key={i} className={`message ${m.role}`}>
            <strong>{m.role}</strong> {m.text}
          </li>
        ))}
      </ol>
      {proposed && (
        <div className="proposed" data-testid="proposed">
          <p>Proposed — run it yourself if you agree:</p>
          <code>{proposed.command}</code>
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
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button type="submit" disabled={sending || text.trim() === ""}>
          {sending ? "Waiting for the reply…" : "Send"}
        </button>
      </form>
    </aside>
  );
}
