/**
 * The chat, docked bottom-left of the Builder, with two modes (Phase 11):
 *
 * - **Profile** — available as soon as a profile is loaded. The chat ticks and
 *   unticks items in the Profile panel ("keep only my Python projects"); the
 *   ticked items can then be saved as a new profile.
 * - **CV** — available once a finished tailoring run exists. The chat edits the
 *   tailored CV, which the Tailor panel draws live (★ pinned, ⚠ flagged).
 *
 * Each mode has its own server-side session (history, undo). A reply is written
 * straight into the React Query entry the matching panel reads, so the panel
 * redraws without a refetch. All edits are applied — and, for the CV,
 * re-validated — server-side; this component only renders what comes back.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { sendChat, sendProfileChat, undoChat, undoProfileChat } from "../lib/api";
import { cvChatKey, profileChatKey, useCvChat, useProfileChat } from "../lib/chatQueries";
import type { ChatSessionView, ChatTurn, ProfileChatView } from "../lib/types";

export type ChatMode = "profile" | "cv";

interface Props {
  /** The loaded profile (Profile mode); `null` when none is. */
  profileId: string | null;
  /** The finished tailoring run (CV mode); `null` until there is one. */
  tailorId: string | null;
  /** Why CV mode is not available yet (e.g. a review is pending). */
  hint?: string;
}

const EXAMPLES: Record<ChatMode, string> = {
  profile:
    "Choose what to keep, e.g. “keep only my Python projects”, “drop jobs before 2015”, " +
    "or “untick all certifications”. Then save the ticked items as a new profile in the " +
    "Profile panel.",
  cv:
    "Ask for changes, e.g. “pin the Acme role”, “drop the dotfiles project”, “shorten the " +
    "summary”, or “regenerate with more focus on Python”. The CV in the Tailor panel updates " +
    "as you go.",
};

export function ChatDock({ profileId, tailorId, hint }: Props) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<ChatMode>("profile");
  const [message, setMessage] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const logRef = useRef<HTMLOListElement>(null);

  // A new tailored CV (or one waiting on its review, whose hint lives in CV
  // mode) is what someone most likely wants next; with the run gone, CV mode
  // has nothing to talk about.
  const hasRun = Boolean(tailorId || hint);
  useEffect(() => {
    setMode(hasRun ? "cv" : "profile");
  }, [hasRun, tailorId]);

  const profileChat = useProfileChat(profileId);
  const cvChat = useCvChat(tailorId);
  const active = mode === "cv" ? cvChat : profileChat;
  const id = mode === "cv" ? tailorId : profileId;
  const history: ChatTurn[] = active.data?.history ?? [];
  const canUndo = Boolean(active.data?.can_undo);

  const store = (target: ChatMode, next: ChatSessionView | ProfileChatView) => {
    if (target === "cv") {
      const view = next as ChatSessionView;
      queryClient.setQueryData(cvChatKey(view.tailor_id), view);
    } else {
      const view = next as ProfileChatView;
      queryClient.setQueryData(profileChatKey(view.profile_id), view);
    }
  };

  const send = useMutation({
    mutationFn: async ({ target, to, text }: { target: ChatMode; to: string; text: string }) =>
      target === "cv" ? sendChat(to, text) : sendProfileChat(to, text),
    onSuccess: (next, { target }) => {
      store(target, next);
      setMessage("");
    },
  });
  const undo = useMutation({
    mutationFn: async ({ target, to }: { target: ChatMode; to: string }) =>
      target === "cv" ? undoChat(to) : undoProfileChat(to),
    onSuccess: (next, { target }) => store(target, next),
  });

  // Keep the newest message in view.
  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [history.length, send.isPending, mode]);

  const ready = Boolean(id && active.data);
  const busy = send.isPending || undo.isPending;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (ready && message.trim() && !busy) {
      send.mutate({ target: mode, to: id as string, text: message.trim() });
    }
  };

  const unavailable = () => {
    if (mode === "profile") {
      return <li className="muted">Load or build a profile to start choosing its items here.</li>;
    }
    return hint ? (
      <li className="warn" role="status">
        {hint}
      </li>
    ) : (
      <li className="muted">Tailor a CV in the Tailor panel — then chat here to refine it.</li>
    );
  };

  return (
    <aside className={collapsed ? "chat-dock collapsed" : "chat-dock"} aria-label="Chat">
      <header className="chat-dock-header">
        <h2>Chat</h2>
        <div className="chat-modes" role="group" aria-label="Chat about">
          {(["profile", "cv"] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={mode === option}
              disabled={busy}
              onClick={() => {
                setMode(option);
                send.reset();
              }}
            >
              {option === "cv" ? "CV" : "Profile"}
            </button>
          ))}
        </div>
        <button
          type="button"
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Expand chat" : "Collapse chat"}
          onClick={() => setCollapsed((value) => !value)}
        >
          {collapsed ? "▴" : "▾"}
        </button>
      </header>

      {!collapsed && (
        <>
          <ol className="chat-log" ref={logRef} aria-label="Conversation">
            {!id && unavailable()}
            {id && active.isPending && <li className="muted">Opening the chat…</li>}
            {id && active.isError && (
              <li role="alert">Could not open the chat: {(active.error as Error).message}</li>
            )}
            {active.data && history.length === 0 && <li className="muted">{EXAMPLES[mode]}</li>}
            {history.map((turn, index) => (
              <li key={index} className={`turn ${turn.role}`}>
                <span className="who">{turn.role === "user" ? "You" : "Assistant"}</span>
                {turn.content}
              </li>
            ))}
            {send.isPending && <li className="turn assistant muted">Thinking…</li>}
          </ol>
          {send.isError && <p role="alert">Message failed: {send.error.message}</p>}
          {undo.isError && <p role="alert">Undo failed: {undo.error.message}</p>}
          <form onSubmit={submit} className="chat-input">
            <label htmlFor="chat-message" className="visually-hidden">
              Message
            </label>
            <textarea
              id="chat-message"
              rows={2}
              value={message}
              disabled={!ready}
              placeholder={
                ready
                  ? `Ask about your ${mode === "cv" ? "CV" : "profile"}… (Enter to send)`
                  : mode === "profile"
                    ? "Load a profile first"
                    : hint
                      ? "Answer the review first"
                      : "Tailor a CV first"
              }
              onChange={(event) => setMessage(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) submit(event);
              }}
            />
            <div className="chat-actions">
              <button type="submit" disabled={!ready || !message.trim() || busy}>
                Send
              </button>
              <button
                type="button"
                disabled={!ready || !canUndo || busy}
                onClick={() => undo.mutate({ target: mode, to: id as string })}
              >
                Undo
              </button>
            </div>
          </form>
        </>
      )}
    </aside>
  );
}
