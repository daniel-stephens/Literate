// Screen 2 (SPEC §3.9): the project chat.
// It is the panel on the right of the frame on every stage (H14-1c2). "Hide chat" collapses it to
// the Chat button, and the choice is remembered in the browser. At scoping a message is the scoping
// run: the agent drafts the protocol, which the stage view then shows for approval. Elsewhere it
// answers and may propose a command; it never runs it.
import "./ChatPanel.css";
import { useContext, useEffect, useRef, useState } from "react";
import "./ChatInterview.css";
import { CanWrite, READ_ONLY, RunHeld } from "../../access";
import { RUNTIME_LABEL, useReviewConfig } from "../../reviewConfig";
import type { PaperOnScreen } from "../../reviewView";
import { stageIndex, stageOf } from "../../stages";
import { useLoadOrder } from "../../data/useLoadOrder";
import { Markdown } from "../synthesis/FileView";
import { markdown } from "../synthesis/fileFormats";
import { api, ApiError, type Attachment, type ChatMessage, type ProposedAction, type RunningJob, type Status } from "../../api";
import { runningNote } from "../../runningJob";
import { useJob } from "../../useJob";
import { useProjectBursts, useProjectEvents } from "../../events";
import Working, { stepLabel } from "./Working";

const POLL_MS = 1000;
/** The person's yes to a restatement, and how a note about an edited answer begins: neither is an
 * answer the person can change (as the server has it, `literate.stages.interview`). */
const CONFIRM_REPLY = "Yes, that's right.";
const EDIT_NOTE = "I changed my earlier answer ";
const POLL_FAILURES = 5; // consecutive failed polls before the job is given up on

/** Where the person's choice to hide the panel is kept ("1" hidden, "0" shown). */
const HIDDEN_KEY = "literate.chat.hidden";
/** The stages whose work area needs the width (the screening queue, the answer grid): there the
 * panel starts hidden, and the person's choice is kept apart from the other stages' (the owner,
 * 2026-12-25). */
const CRAMPED = new Set(["filter", "review"]);
const CRAMPED_KEY = "literate.chat.hidden.cramped";
/** Under this width the panel opens over the page, so it starts hidden (index.css). */
const NARROW = "(max-width: 880px)";

/** Whether the panel starts hidden: the person's last choice, or with none made, only in a narrow
 * window. A storage that cannot be read (private mode) means no choice, never an error. */
function startsHidden(cramped: boolean): boolean {
  try {
    const kept = window.localStorage.getItem(cramped ? CRAMPED_KEY : HIDDEN_KEY);
    if (kept !== null) return kept === "1";
  } catch {
    // no choice can be read: the default below
  }
  return cramped || (typeof window.matchMedia === "function" && window.matchMedia(NARROW).matches);
}

function keepHidden(cramped: boolean, hidden: boolean): void {
  try {
    window.localStorage.setItem(cramped ? CRAMPED_KEY : HIDDEN_KEY, hidden ? "1" : "0");
  } catch {
    // the choice lasts for this page only
  }
}

/** `viewing` is the stage shown beside the chat; null means the project's current stage. `person`
 * is who attaches documents (the chat itself needs no name). */
type Place = { checkpoint: string; status: Status; job?: RunningJob | null } | null;
/** The scoping interview is open: a message talks to it (before the draft awaits review). */
const interviewing = (at: Place) => at?.checkpoint === "scoping" && at.status !== "awaiting_review" && at.status !== "approved";
/** A scoping draft awaits review: a message asks the agent to revise it. */
const draftInReview = (at: Place) => at?.checkpoint === "scoping" && at.status === "awaiting_review";

/** What each proposed action says and its button (#1084). */
const PROPOSAL: Record<ProposedAction["kind"], { lead: string; button: string }> = {
  start_scoping: {
    lead: "Start scoping with this as your brief? The settings are kept; the scoping agent then asks what it needs.",
    button: "Start scoping with this",
  },
  send_back: { lead: "Send the draft back to its agent with this note?", button: "Send back with this note" },
  run: { lead: "Run the agent for this step again, with this request?", button: "Run it" },
};

export default function ChatPanel({
  slug,
  viewing = null,
  person = "",
  paper = null,
}: {
  slug: string;
  viewing?: string | null;
  person?: string;
  /** The paper on show in the Review workspace: a message to the chat agent says which (H5-12). */
  paper?: PaperOnScreen | null;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [proposed, setProposed] = useState<ProposedAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [place, setPlace] = useState<Place>(null);
  const placeLoads = useLoadOrder();
  const historyLoads = useLoadOrder();
  const [jobId, setJobId] = useState<string | null>(null);
  const [exploring, setExploring] = useState(false); // the job running is an explore, not a draft
  const [revising, setRevising] = useState(false); // the job running revises a draft awaiting review
  const [ready, setReady] = useState(false); // the interview says it has enough to draft
  // the person's choice for the stages that need the width, and for the others
  const [choice, setChoice] = useState(() => ({ cramped: startsHidden(true), other: startsHidden(false) }));
  const [opened, setOpened] = useState(false); // brought back with the Chat button: the cursor goes to the box
  const [seen, setSeen] = useState(0); // messages already read while the panel was shown
  // the agent restated the last answer and holds its next question for the person's yes (H9-1d)
  const [pending, setPending] = useState(false);
  const [steps, setSteps] = useState<string[]>([]); // what the agent did for the reply awaited (#1068)
  const [streamed, setStreamed] = useState(""); // the chat agent's reply so far, as it is written (#1088)
  const [confirming, setConfirming] = useState(false);
  const [loaded, setLoaded] = useState(false); // the chat's history has been read once
  const askedToOpen = useRef(false); // the interview's opening was asked for
  const box = useRef<HTMLTextAreaElement>(null);
  // the earlier answer being reworded (its time), and its new wording so far (H9-1d6)
  const [editingAt, setEditingAt] = useState<string | null>(null);
  const [rewording, setRewording] = useState("");
  const list = useRef<HTMLOListElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [attached, setAttached] = useState<Attachment[]>([]);
  const [attaching, setAttaching] = useState(false);
  const named = person.trim() !== "";
  const canWrite = useContext(CanWrite); // false for a read-only member (H12-2b)
  const agent = useReviewConfig(slug).config;
  const loadedOnce = useRef(false);
  const showingNow = useRef(false);

  // the person's documents are attached on the Scoping page, whenever it is shown: before, during
  // and after scoping (Explore and Draft the protocol follow the stage the review is at)
  // "done" before the review is complete is the stage the review is at, as on the page (StageView)
  const asked = viewing === "done" && place?.checkpoint !== "done" ? null : viewing;
  const shown = asked ?? (place ? stageOf(place.checkpoint) : null);
  const cramped = shown !== null && CRAMPED.has(shown);
  const hidden = cramped ? choice.cramped : choice.other;
  const setHidden = (value: boolean) => setChoice((now) => (cramped ? { ...now, cramped: value } : { ...now, other: value }));
  const onScoping = place !== null && shown === "scoping";
  const scoping = interviewing(place);
  // a draft awaiting review: a message asks for changes, and the agent drafts the next version
  const revisable = draftInReview(place);
  // once scoping is approved the interview is over: its last question is no longer pending, so it
  // loses its "Why I ask / For example" lines and is folded (#907)
  const scopingDone =
    place !== null &&
    (stageIndex(place.checkpoint) > stageIndex("scoping") || (place.checkpoint === "scoping" && place.status === "approved"));
  // once scoping is approved its interview is folded under one line, the later messages after it
  // messages from before the interview (the Project page's chat) stay above the fold, the rest after it
  const indexed = messages.map((m, i) => ({ m, i }));
  const firstInterview = messages.findIndex((m) => m.stage === "scoping");
  const interview = indexed.filter(({ m }) => m.stage === "scoping");
  const earlier = indexed.filter(({ m, i }) => m.stage !== "scoping" && i < firstInterview);
  const later = indexed.filter(({ m, i }) => m.stage !== "scoping" && i > firstInterview);
  const folded = scopingDone && interview.length > 0;
  // the paper goes with a message to the chat agent only: the scoping agent is not told of it
  // nor is a calibration paper nobody has answered yet: the answer must be the person's own (rule 5)
  const onScreen = scoping || revisable ? null : paper;
  const reading = onScreen?.withheld ? null : onScreen;
  // on Scoping with a draft to check: the state the Ink mock-up's agent panel was signed off in
  const checking = revisable && onScoping;

  // a job this panel did not start (a direction's draft, another tab, before a reload): on Scoping
  // its buttons wait for it too, as the server would refuse them (#953)
  const [ended, setEnded] = useState<string | null>(null); // kept, in case the next read fails
  const placeJob = place?.checkpoint === "scoping" ? (place.job ?? null) : null;
  const other = jobId === null && placeJob?.job_id !== ended ? placeJob : null;
  const otherId = other?.job_id ?? null;
  // a 409 is on screen: it goes with the job that was the reason for it
  const clashed = useRef(false);
  useJob(
    slug,
    otherId,
    () => {
      setEnded(otherId);
      if (clashed.current) setError(null);
      clashed.current = false;
      setRevision((n) => n + 1);
    },
    true,
  );
  const waiting = jobId !== null || other !== null; // for a job, whoever started it
  const blocked = sending || waiting;
  // no model connection on a server without models of its own (#995): a turn or a run would be refused
  const runHeld = useContext(RunHeld);

  useEffect(() => {
    // a newer read does not drop these, so a run's events cannot keep them old (#890)
    const placeLoad = placeLoads.start(slug);
    const historyLoad = historyLoads.start(slug);
    api
      .status(slug)
      .then((loaded) => {
        if (placeLoad.take()) setPlace({ checkpoint: loaded.checkpoint, status: loaded.status, job: loaded.job });
      })
      .catch((err: Error) => {
        // a failure shows only if no later read has started: that one may still answer (#890 R1-3)
        if (placeLoad.seq === placeLoads.started() && placeLoad.take()) setError(err.message);
      });
    api
      .chatHistory(slug)
      .then((data) => {
        if (!historyLoad.take()) return;
        setMessages(data.messages);
        // history from before the page opened, or read while showing, is not new
        if (!loadedOnce.current || showingNow.current) setSeen(data.messages.length);
        loadedOnce.current = true;
        setLoaded(true);
      })
      .catch((err: Error) => {
        if (historyLoad.seq === historyLoads.started() && historyLoad.take()) setError(err.message);
      });
  }, [slug, revision, placeLoads, historyLoads]);

  // each tool the agent uses while a reply or a run is awaited, as it records it (#1068)
  useProjectEvents(slug, (kind, data) => {
    if (kind !== "tool.call" || (!sending && jobId === null)) return;
    try {
      const record = JSON.parse(data ?? "{}") as { data?: { tool?: unknown; ok?: unknown } };
      const tool = record.data?.tool;
      // a refused or failed call did nothing: it is not a step taken (a withheld paper, rule 5)
      if (typeof tool === "string" && record.data?.ok !== false) setSteps((now) => [...now, stepLabel(tool)]);
    } catch {
      // a record the stream could not give whole: no step to show
    }
  });

  // agent.run is the last thing a chat turn records, so the reply is there when it arrives;
  // "open" covers anything recorded before the stream started
  // once per burst of events (H14-3c): a run records several at once
  useProjectBursts(slug, (kinds) => {
    if (kinds.some((kind) => kind === "agent.run" || kind === "open" || kind === "job.queued" || kind.startsWith("stage."))) setRevision((n) => n + 1);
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

  // the agent's restatement waits for a yes or a correction: only while it is the last word, and
  // not while a reply or a job is under way
  const askToConfirm =
    scoping && pending && canWrite && !sending && jobId === null && messages[messages.length - 1]?.role === "agent";

  const showing = !hidden;
  // the list is drawn once the stage is known, or its read failed (the early return below)
  const drawn = place !== null || error !== null;
  // The panel is also shown and hidden by moving between stages (Filter and Review start it
  // hidden): what is on screen is read, and the cursor goes to the box only when the Chat button
  // brought the panel back, not when a stage did.
  if (showing && seen !== messages.length) setSeen(messages.length);
  if (hidden && opened) setOpened(false);
  useEffect(() => {
    showingNow.current = showing;
    const empty = messages.length === 0 && jobId === null; // the welcome reads from the top
    // the yes / not quite buttons come from another read than the messages: scroll for them too
    if (showing && list.current && !empty) list.current.scrollTop = list.current.scrollHeight;
    // the list is drawn only once the review's stage is known, which may come after the
    // messages: scroll then too, or a reloaded page opens the chat at its first message (#858)
  }, [showing, messages.length, jobId, askToConfirm, drawn, folded, steps.length, sending, streamed.length]);

  // the person's own documents, shown and attached where scoping happens
  useEffect(() => {
    if (!onScoping) return;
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
  }, [slug, onScoping]);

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

  // a fresh scoping opens with the agent's first question instead of an empty box (H9-1d); the
  // server posts it at most once, whoever asks
  const fresh = scoping && place?.status === "not_started" && loaded && messages.length === 0;
  useEffect(() => {
    if (!fresh || !canWrite || askedToOpen.current) return;
    askedToOpen.current = true;
    api
      .openScoping(slug)
      // read again whatever it answers: another tab or member may have opened it just before
      .then(() => setRevision((n) => n + 1))
      .catch((err: ApiError) => {
        // an older server has no such route: the chat stays as it was; anything else is said
        if (err.status !== 404 && err.status !== 405) setError(err.message);
      });
  }, [fresh, canWrite, slug]);

  /** A new action: what the last one was refused for is over, and so is waiting to clear it. */
  function clearError() {
    clashed.current = false;
    setError(null);
  }

  /** Say why the server refused; when the review is not as shown here (409), read it again too. */
  function refused(err: unknown) {
    setError((err as Error).message);
    clashed.current = err instanceof ApiError && err.status === 409;
    if (clashed.current) setRevision((n) => n + 1);
  }

  /** The person agrees with the agent's restatement: the held question is posted, no model call. */
  async function confirm() {
    if (confirming || sending) return;
    setConfirming(true);
    clearError();
    try {
      await api.confirmScoping(slug, person.trim());
      setPending(false);
      setRevision((n) => n + 1);
    } catch (err) {
      refused(err);
    } finally {
      setConfirming(false);
    }
  }

  /** Reword one of the person's earlier answers: the agent replies to the change at the end of
   * the conversation, which is not rewound. */
  async function saveAnswer(time: string) {
    const wording = rewording.trim();
    if (blocked || runHeld !== null || wording === "") return;
    setSending(true);
    setSteps([]);
    clearError();
    try {
      const reply = await api.talk(slug, wording, { time, by: person.trim() });
      setReady(reply.ok && reply.ready);
      setPending(reply.ok && typeof reply.pending === "string");
      if (!reply.ok) setError(`The scoping agent could not answer: ${reply.reason}`);
      setEditingAt(null);
      setRevision((n) => n + 1);
    } catch (err) {
      refused(err); // the wording stays in the form
    } finally {
      setSending(false);
    }
  }

  async function attach(files: File[]) {
    if (files.length === 0) return;
    setAttaching(true);
    clearError();
    const failed: string[] = [];
    for (const file of files) {
      try {
        const added = await api.attach(slug, person.trim(), file);
        setAttached((current) => [...current.filter((a) => a.name !== added.name), added].sort(byName));
      } catch (err) {
        failed.push((err as Error).message);
        if (err instanceof ApiError && err.status === 409) setRevision((n) => n + 1);
      }
    }
    if (failed.length > 0) setError(`Not attached: ${failed.join("; ")}`);
    setAttaching(false);
  }

  async function detach(name: string) {
    clearError();
    try {
      await api.detach(slug, person.trim(), name);
      setAttached((current) => current.filter((a) => a.name !== name));
    } catch (err) {
      refused(err);
    }
  }

  function hide() {
    setHidden(true);
    keepHidden(cramped, true);
    setSeen(messages.length);
  }

  function show() {
    setHidden(false);
    keepHidden(cramped, false);
    setOpened(true);
  }

  async function send(event?: React.FormEvent) {
    event?.preventDefault();
    if (blocked || runHeld !== null || text.trim() === "") return;
    const message = text;
    let heard = false; // part of the reply arrived: the server has the turn and records it (#1088)
    setSending(true);
    setSteps([]);
    setProposed(null);
    clearError();
    try {
      // Right after Start scoping the panel may still hold the project's place until the stage's
      // events reach it: read where the review is before sending, so the message reaches the
      // interview and not the chat agent (#468). Only before scoping, so a turn costs no extra read.
      // A failed read goes to the catch below, which gives the text back and says why: sending on
      // the old place would take the message to the chat agent again.
      let at = place;
      if (at === null || at.checkpoint === "project") {
        const ticket = placeLoads.start(slug); // ordered with the panel's other reads of the place
        const fresh = await api.status(slug);
        at = { checkpoint: fresh.checkpoint, status: fresh.status };
        if (ticket.take()) setPlace(at);
      }
      if (interviewing(at)) {
        // the interview: the agent asks what it needs and drafts only when asked
        setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
        setText("");
        const reply = await api.talk(slug, message);
        setReady(reply.ok && reply.ready);
        setPending(reply.ok && typeof reply.pending === "string");
        if (!reply.ok) setError(`The scoping agent could not answer: ${reply.reason}`);
        setRevision((n) => n + 1);
      } else if (draftInReview(at)) {
        setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
        setText("");
        setRevising(true);
        setJobId((await api.revise(slug, person.trim(), message)).job_id);
      } else {
        // shown at once, as the interview does; a refusal reloads the chat and gives the text back
        const stage = at?.checkpoint ?? "project";
        setMessages((current) => [...current, { role: "user", text: message, stage, time: "" }]);
        setText("");
        const reply = await api.chatStream(slug, message, paper?.withheld ? undefined : paper?.id, (soFar) => {
          heard = true;
          setStreamed(soFar);
        });
        setProposed(reply.proposed);
        // the finished reply stays on screen until the chat, read again, brings the recorded one
        const said = reply.ok ? reply.reply : null;
        setStreamed(""); // in the same render as the message that takes its place: never shown twice
        if (said) setMessages((current) => [...current, { role: "agent", text: said, stage, time: "" }]);
        setError(reply.ok ? null : `The chat agent could not answer: ${reply.reason}`);
        setRevision((n) => n + 1);
      }
    } catch (err) {
      setRevising(false);
      setRevision((n) => n + 1);
      if (heard) {
        // the connection dropped mid-reply: the server finishes and records the turn, so sending
        // the message again would pay for and record it twice (R1-7)
        setError("The connection dropped while the reply was coming. It is still recorded: it shows here once it is done.");
      } else {
        // nothing was recorded: give the text back and show the chat as the server has it
        setText(message);
        refused(err);
      }
    } finally {
      setSending(false);
      setStreamed(""); // the recorded reply, read again, takes its place
    }
  }

  /** Do what the chat agent proposed, on the person's click (#1084): the agent never acts alone.
   * A refusal says why and keeps the proposal, so the person can try again. */
  async function act(action: ProposedAction) {
    if (blocked || runHeld !== null) return;
    const by = person.trim();
    setSending(true);
    setSteps([]);
    clearError();
    try {
      if (action.kind === "start_scoping") {
        await api.approve(slug, "project", by);
        setProposed(null);
        setPlace({ checkpoint: "scoping", status: "not_started" });
        if (action.text.trim()) {
          // the brief is the person's first message to the scoping interview
          setMessages((current) => [...current, { role: "user", text: action.text, stage: "scoping", time: "" }]);
          try {
            const reply = await api.talk(slug, action.text);
            setReady(reply.ok && reply.ready);
            setPending(reply.ok && typeof reply.pending === "string");
            if (!reply.ok) setError(`The scoping agent could not answer: ${reply.reason}`);
          } catch (err) {
            // scoping has started but the brief was not sent: it goes back in the box to send (R1-1)
            setText((typed) => (typed.trim() ? typed : action.text));
            throw err;
          }
        }
      } else if (action.kind === "send_back") {
        // never at scoping: there a message goes to the interview or revises the draft, not to
        // the chat agent, so the chat proposes nothing (R1-2)
        await api.sendBack(slug, action.checkpoint, by, action.text);
        setProposed(null);
      } else {
        const job = await api.run(slug, action.checkpoint, action.text);
        setProposed(null);
        setJobId(job.job_id);
      }
    } catch (err) {
      refused(err);
    } finally {
      setSending(false);
      setRevision((n) => n + 1);
    }
  }

  /** Start the draft from the conversation so far; a message in the box goes with it. */
  async function draft() {
    if (blocked || runHeld !== null) return;
    const message = text.trim();
    setSending(true);
    setSteps([]); // a new wait starts with no steps (R1-1)
    setProposed(null);
    clearError();
    try {
      if (message) setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
      setText("");
      setJobId((await api.runScoping(slug, message)).job_id);
    } catch (err) {
      refused(err);
    } finally {
      setSending(false);
    }
  }

  /** Ask for directions instead of a draft: the message, if any, says what interests the person. */
  async function explore() {
    if (blocked || runHeld !== null) return;
    const message = text.trim();
    setSending(true);
    setSteps([]); // a new wait starts with no steps (R1-1)
    setProposed(null);
    clearError();
    try {
      if (message) setMessages((current) => [...current, { role: "user", text: message, stage: "scoping", time: "" }]);
      setText("");
      setExploring(true);
      setJobId((await api.explore(slug, message)).job_id);
    } catch (err) {
      setExploring(false);
      refused(err);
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
        : "Ask about the review, its papers or what to do next.";

  if (!drawn) return null; // which stage is shown is not known yet

  /** One of the person's own answers in the interview, which they may reword now. */
  const canEdit = (m: ChatMessage) =>
    scoping &&
    canWrite &&
    named &&
    !sending &&
    jobId === null &&
    m.role === "user" &&
    m.stage === "scoping" &&
    m.time !== "" && // a message just typed, not yet read back from the server
    m.text !== CONFIRM_REPLY &&
    !m.text.startsWith(EDIT_NOTE);

  const unread = showing ? 0 : messages.slice(seen).filter((m) => m.role !== "user").length;
  if (hidden) {
    return (
      <button
        type="button"
        className="chat-launcher"
        aria-label={unread > 0 ? `Open chat, ${unread} new` : "Open chat"}
        aria-expanded={false}
        onClick={show}
      >
        <ChatIcon />
        <span>Chat</span>
        {unread > 0 && <span className="badge">{unread}</span>}
      </button>
    );
  }

  /** One message of the list, folded interview or not. */
  const messageItem = (m: ChatMessage, i: number) => (
    <li key={i} className={`message ${m.role}`}>
      <span className="who" title={m.time ? new Date(m.time).toLocaleString() : undefined}>
        {ROLE_LABEL[m.role]}
      </span>
      {editingAt !== null && editingAt === m.time ? (
        <form
          className="message-edit"
          aria-label="Change this answer"
          onSubmit={(event) => {
            event.preventDefault();
            void saveAnswer(m.time);
          }}
        >
          <textarea aria-label="Your answer" value={rewording} autoFocus onChange={(e) => setRewording(e.target.value)} />
          <span className="message-edit-buttons">
            <button
              type="submit"
              className="small"
              disabled={blocked || runHeld !== null || rewording.trim() === "" || rewording.trim() === m.text}
            >
              Save
            </button>
            <button
              type="button"
              className="secondary small"
              disabled={sending}
              onClick={() => {
                setEditingAt(null);
                clearError();
              }}
            >
              Cancel
            </button>
          </span>
        </form>
      ) : m.role === "agent" ? (
        // the agent writes Markdown: shown formatted, as React elements, never as HTML (#1086)
        <div className="bubble chat-md">
          <Markdown blocks={markdown(m.text, { breaks: true })} className="chat-md-body" />
        </div>
      ) : (
        <p>
          {m.text}
          {m.edited_from && (
            <span className="message-edited" title={`First: ${m.edited_from}`}>
              {" "}
              edited
            </span>
          )}
        </p>
      )}
      {canEdit(m) && editingAt === null && (
        <button
          type="button"
          className="link message-tools"
          onClick={() => {
            setRewording(m.text);
            setEditingAt(m.time);
          }}
        >
          Edit
        </button>
      )}
      {m.quote && <p className="message-quote">You said: “{m.quote}”</p>}
      {m.why && !scopingDone && (
        <p className="message-aside">
          <strong>Why I ask:</strong> {m.why}
        </p>
      )}
      {m.example && !scopingDone && (
        <p className="message-aside">
          <strong>For example:</strong> {m.example}
        </p>
      )}
    </li>
  );

  return (
    <aside
      className={checking ? "chat docked checking" : "chat docked"}
      aria-label="Project chat"
    >
      <header className="chat-head">
        {checking ? (
          <>
            <span className="logo" aria-hidden="true">
              L
            </span>
            <div>
              <h2>Scoping agent</h2>
              <p className="lead agent-state">{canWrite ? "Revises the draft when you ask" : "Revises the draft when asked"}</p>
            </div>
          </>
        ) : (
          <div>
            <h2>Chat</h2>
            <p className="lead">{lead}</p>
          </div>
        )}
        <button type="button" className="icon" aria-label="Hide chat" title="Hide chat" onClick={hide}>
          ×
        </button>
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
        {folded ? (
          <>
            {earlier.map(({ m, i }) => messageItem(m, i))}
            {/* the finished interview, folded: it no longer reads as the agent still asking (#907) */}
            <li className="message interview-fold">
              <details>
                <summary>
                  The scoping interview <span className="hint">({interview.length} {interview.length === 1 ? "message" : "messages"})</span>
                </summary>
                <ol className="messages-folded">{interview.map(({ m, i }) => messageItem(m, i))}</ol>
              </details>
            </li>
            {later.map(({ m, i }) => messageItem(m, i))}
          </>
        ) : (
          messages.map((m, i) => messageItem(m, i))
        )}
        {askToConfirm && (
          <li className="message confirm">
            <span className="confirm-buttons">
              <button
                type="button"
                disabled={confirming || other !== null}
                onClick={() => void confirm()}
              >
                Yes, that&apos;s right
              </button>
              <button type="button" className="secondary" disabled={confirming} onClick={() => box.current?.focus()}>
                Not quite
              </button>
            </span>
            <span className="hint">Yes shows the agent&apos;s next question. Not quite: say what is wrong in the box below.</span>
          </li>
        )}
        {sending && streamed !== "" ? (
          // the reply as it is written (#1088), formatted as the recorded one will be
          <li className="message agent streaming" aria-live="polite">
            <span className="who">Literate</span>
            <div className="bubble chat-md">
              <Markdown blocks={markdown(streamed, { breaks: true })} className="chat-md-body" />
            </div>
          </li>
        ) : (jobId !== null || sending) && (
          <Working
            steps={steps}
            label={
              jobId === null
                ? undefined
                : exploring
                  ? "Exploring directions…"
                  : revising
                    ? "Revising the draft…"
                    : "Drafting the protocol…"
            }
          />
        )}
      </ol>
      {proposed && canWrite && place?.checkpoint === proposed.checkpoint && (
        <div className="proposed" data-testid="proposed" role="group" aria-label="The agent suggests">
          <p>{PROPOSAL[proposed.kind].lead}</p>
          {proposed.text.trim() && <blockquote>{proposed.text}</blockquote>}
          <span className="proposed-buttons">
            <button
              type="button"
              className="small"
              disabled={blocked || runHeld !== null || (proposed.kind !== "run" && !named)}
              onClick={() => void act(proposed)}
            >
              {PROPOSAL[proposed.kind].button}
            </button>
            <button type="button" className="secondary small" disabled={sending} onClick={() => setProposed(null)}>
              Not now
            </button>
          </span>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {onScoping && <AttachedList attached={attached} named={named && canWrite} waiting={waiting} onDetach={(name) => void detach(name)} />}
      {!canWrite && <p className="hint chat-read-only">Your role in this review is read-only: you can read the chat but not write in it.</p>}
      <form hidden={!canWrite} onSubmit={(e) => void send(e)}>
        {reading && (
          <p className="chat-paper" title={reading.title}>
            <span className="hint">About the paper on screen:</span> {reading.title}
          </p>
        )}
        {onScreen?.withheld && <p className="hint">I can talk about this paper once you&apos;ve answered it.</p>}
        <textarea
          ref={box}
          aria-label="Message"
          className="message-input"
          placeholder={
            scoping
              ? "Say what this review should cover, or answer the agent"
              : revisable
                ? "What should change in the draft?"
                : reading
                  ? "Ask about this paper, or about the review"
                  : "Ask about the brief, the protocol, or what to do next"
          }
          value={text}
          autoFocus={opened}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void send();
            }
          }}
        />
        {runHeld !== null && !waiting && (
          <p className="hint" role="status">
            {runHeld}
          </p>
        )}
        <div className="send-row">
          <span className="hint">
            {agent?.runtime || agent?.model
              ? `Agent: ${[agent.runtime ? (RUNTIME_LABEL[agent.runtime] ?? agent.runtime) : null, agent.model].filter(Boolean).join(" · ")}`
              : "Enter to send, Shift+Enter for a new line"}
          </span>
          <span className="send-buttons">
            {onScoping && (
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
                  disabled={attaching || waiting}
                  title="Attach your own documents (PDF, Word, .txt, .md): the agent reads them when it drafts, chats or explores"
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
                disabled={blocked || runHeld !== null}
                title="Not sure yet? Get a few directions to choose from, each with a suggested search"
                onClick={() => void explore()}
              >
                {jobId !== null && exploring ? "Exploring…" : "Explore"}
              </button>
            )}
            {scoping && !revising && (
              <button
                type="button"
                className={ready ? undefined : "secondary"}
                disabled={blocked || runHeld !== null}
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
              disabled={blocked || runHeld !== null || text.trim() === ""}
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
      {/* what to do with the draft is said here, at the foot, not in the head's hint */}
      {other !== null && (
        <p className="chat-ready waiting" role="status">
          {runningNote(other)} You can go on once it has finished.
        </p>
      )}
      {checking && jobId === null && other === null && (
        <p className="chat-ready">
          {canWrite ? "The draft is ready. Approve it or send it back on the left." : "The draft is ready and waits for a decision."}
        </p>
      )}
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

const ATTACH_TYPES = ".pdf,.docx,.txt,.md";

const byName = (a: Attachment, b: Attachment) => a.name.localeCompare(b.name);

/** The attached documents as chips, each with its size and a remove button. */
function AttachedList({
  attached,
  named,
  waiting,
  onDetach,
}: {
  attached: Attachment[];
  named: boolean;
  /** A job runs: the server refuses the removal until it ends. */
  waiting: boolean;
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
            disabled={!named || waiting}
            title={named ? "The agent stops reading it; a copy is kept in the review's record" : READ_ONLY}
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
