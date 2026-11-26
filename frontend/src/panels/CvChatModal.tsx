/**
 * Phase 10 — refine a tailored CV by chatting with the LLM.
 *
 * Two pieces sharing one React Query entry (`["chat", tailorId]`), so a turn
 * sent from one is drawn by the other immediately:
 *
 * - `ChatDock` — the conversation, always docked bottom-left of the Builder.
 *   Disabled (with a hint) until a finished tailoring run exists.
 * - `CvChatModal` — the pop-up with the live CV preview (★ pinned, ⚠ flagged)
 *   and the "Save CV as" / "Save profile as" forms.
 *
 * Every change is applied and re-validated server-side; these components only
 * render what the server returns.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";

import {
  ApiError,
  getChat,
  saveChatCv,
  saveChatProfile,
  sendChat,
  undoChat,
} from "../lib/api";
import type {
  ChatSessionView,
  Experience,
  PinSet,
  SavedCvResponse,
  TailoredCV,
  ValidationResult,
} from "../lib/types";

const experienceKey = (exp: Experience) => `${exp.title} at ${exp.company}`;

const chatKey = (tailorId: string) => ["chat", tailorId];

/** The chat session for a run; disabled while there is no run. */
function useChatSession(tailorId: string | null) {
  return useQuery<ChatSessionView>({
    queryKey: chatKey(tailorId ?? ""),
    queryFn: ({ signal }) => getChat(tailorId as string, signal),
    enabled: Boolean(tailorId),
  });
}

// --- Chat dock (bottom-left) ---------------------------------------------------

interface DockProps {
  /** The finished tailoring run to chat about; `null` until there is one. */
  tailorId: string | null;
  /** Why the chat is not available yet (e.g. a review is pending); shown instead of the default hint. */
  hint?: string;
  /** Open the preview pop-up (also done automatically after each reply). */
  onOpenPreview: () => void;
}

export function ChatDock({ tailorId, hint, onOpenPreview }: DockProps) {
  const queryClient = useQueryClient();
  const [message, setMessage] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const logRef = useRef<HTMLOListElement>(null);
  const chat = useChatSession(tailorId);
  const session = chat.data;

  const store = (next: ChatSessionView) =>
    queryClient.setQueryData(chatKey(next.tailor_id), next);

  const send = useMutation({
    mutationFn: (text: string) => sendChat(tailorId as string, text),
    onSuccess: (next) => {
      store(next);
      setMessage("");
      onOpenPreview(); // show what the reply changed
    },
  });
  const undo = useMutation({
    mutationFn: () => undoChat(tailorId as string),
    onSuccess: store,
  });

  // Keep the newest message in view.
  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [session?.history.length, send.isPending]);

  const ready = Boolean(tailorId && session);
  const busy = send.isPending || undo.isPending;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (ready && message.trim() && !busy) send.mutate(message.trim());
  };

  return (
    <aside className={collapsed ? "chat-dock collapsed" : "chat-dock"} aria-label="CV chat">
      <header className="chat-dock-header">
        <h2>CV chat</h2>
        {ready && (
          <button type="button" onClick={onOpenPreview}>
            Preview &amp; save
          </button>
        )}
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
            {!tailorId &&
              (hint ? (
                <li className="warn" role="status">
                  {hint}
                </li>
              ) : (
                <li className="muted">
                  Load a profile and tailor a CV — then chat here to refine it.
                </li>
              ))}
            {tailorId && chat.isPending && <li className="muted">Opening the chat…</li>}
            {chat.isError && (
              <li role="alert">Could not open the chat: {(chat.error as Error).message}</li>
            )}
            {session && session.history.length === 0 && (
              <li className="muted">
                Ask for changes, e.g. “pin the Acme role”, “drop the dotfiles project”,
                “shorten the summary”, or “regenerate with more focus on Python”.
              </li>
            )}
            {session?.history.map((turn, index) => (
              <li key={index} className={`turn ${turn.role}`}>
                <span className="who">{turn.role === "user" ? "You" : "Assistant"}</span>
                {turn.content}
              </li>
            ))}
            {send.isPending && <li className="turn assistant muted">Thinking…</li>}
          </ol>
          {send.isError && <p role="alert">Message failed: {send.error.message}</p>}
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
                  ? "Type a request… (Enter to send)"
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
                disabled={!ready || !session?.can_undo || busy}
                onClick={() => undo.mutate()}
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

// --- Preview pop-up --------------------------------------------------------------

function CvPreview({
  draft,
  pins,
  validation,
}: {
  draft: TailoredCV;
  pins: PinSet;
  validation: ValidationResult;
}) {
  const flagged = new Set(validation.flags.map((flag) => flag.item));
  const lower = (items: string[]) => new Set(items.map((item) => item.toLowerCase()));
  const pinnedSkills = lower(pins.skills);
  const pinnedProjects = lower(pins.projects);
  const mark = (pinned: boolean, text: string) => (
    <>
      {pinned && <span className="pin" title="Pinned">★ </span>}
      {flagged.has(text) && <span className="flag" title="Can't be traced to your profile">⚠ </span>}
    </>
  );

  return (
    <article className="cv-preview" aria-label="CV preview">
      <h3>
        {mark(false, draft.headline)}
        {draft.headline}
      </h3>
      <p>
        {mark(false, draft.summary)}
        {draft.summary}
      </p>
      {draft.selected_experiences.length > 0 && <h4>Experience</h4>}
      {draft.selected_experiences.map((exp, index) => (
        <section key={`${experienceKey(exp)}-${index}`}>
          <p>
            <strong>
              {mark(pins.experiences.includes(experienceKey(exp)), experienceKey(exp))}
              {exp.title}
            </strong>{" "}
            · {exp.company}
            {(exp.start_date || exp.end_date) && (
              <span className="muted">
                {" "}
                ({[exp.start_date, exp.end_date].filter(Boolean).join(" – ")})
              </span>
            )}
          </p>
          <ul>
            {exp.bullets.map((bullet, bi) => (
              <li key={bi} className={flagged.has(bullet) ? "flagged" : undefined}>
                {mark(false, bullet)}
                {bullet}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {draft.selected_projects.length > 0 && <h4>Projects</h4>}
      {draft.selected_projects.map((project, index) => (
        <p key={`${project.name}-${index}`}>
          <strong>
            {mark(pinnedProjects.has(project.name.toLowerCase()), project.name)}
            {project.name}
          </strong>
          {project.description && ` — ${project.description}`}
        </p>
      ))}
      {draft.highlighted_skills.length > 0 && <h4>Skills</h4>}
      <p>
        {draft.highlighted_skills.map((skill, index) => (
          <span key={skill} className="skill">
            {index > 0 && ", "}
            {mark(pinnedSkills.has(skill.toLowerCase()), skill)}
            {skill}
          </span>
        ))}
      </p>
    </article>
  );
}

interface ModalProps {
  tailorId: string;
  onClose: () => void;
  /** Called with the new id after "Save profile as" succeeds. */
  onProfileSaved?: (profileId: string) => void;
}

export function CvChatModal({ tailorId, onClose, onProfileSaved }: ModalProps) {
  const queryClient = useQueryClient();
  const [cvName, setCvName] = useState("");
  const [approveFlagged, setApproveFlagged] = useState(false);
  const [nameTaken, setNameTaken] = useState(false);
  const [saved, setSaved] = useState<SavedCvResponse | null>(null);
  const [profileName, setProfileName] = useState("");
  const [savedProfile, setSavedProfile] = useState<string | null>(null);

  const chat = useChatSession(tailorId);
  const session = chat.data;

  // A new reply (from the dock) makes earlier download links stale.
  const historyLength = session?.history.length ?? 0;
  useEffect(() => setSaved(null), [historyLength]);

  const saveCv = useMutation({
    mutationFn: (overwrite: boolean) =>
      saveChatCv(tailorId, { filename: cvName, approveFlagged, overwrite }),
    onSuccess: (result) => {
      setSaved(result);
      setNameTaken(false);
    },
    onError: (error) => {
      setNameTaken(
        error instanceof ApiError && error.status === 409 && /already exists/.test(error.message),
      );
    },
  });
  const saveProfile = useMutation({
    mutationFn: () => saveChatProfile(tailorId, profileName.trim()),
    onSuccess: (result) => {
      setSavedProfile(result.profile_id);
      queryClient.invalidateQueries({ queryKey: ["profiles"] });
      onProfileSaved?.(result.profile_id);
    },
  });

  // Escape closes the pop-up, as any dialog should.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const flags = session?.validation.flags ?? [];

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="cv-chat-heading"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="modal-header">
          <h2 id="cv-chat-heading">Refine CV</h2>
          <span className="muted">Chat in the box at the bottom-left</span>
          <button type="button" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </header>

        {chat.isPending && <p className="muted">Opening the chat…</p>}
        {chat.isError && (
          <p role="alert">Could not open the chat: {(chat.error as Error).message}</p>
        )}

        {session && (
          <>
            <CvPreview
              draft={session.draft}
              pins={session.pins}
              validation={session.validation}
            />

            <footer className="modal-footer">
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  saveCv.mutate(false);
                }}
              >
                <label htmlFor="cv-name">Save CV as</label>
                <input
                  id="cv-name"
                  value={cvName}
                  placeholder="e.g. Acme backend"
                  onChange={(event) => {
                    setCvName(event.target.value);
                    setNameTaken(false);
                  }}
                />
                {flags.length > 0 && (
                  <label>
                    <input
                      type="checkbox"
                      checked={approveFlagged}
                      onChange={(event) => setApproveFlagged(event.target.checked)}
                    />
                    Approve {flags.length} flagged claim(s)
                  </label>
                )}
                <button type="submit" disabled={!cvName.trim() || saveCv.isPending}>
                  {saveCv.isPending ? "Saving…" : "Save CV"}
                </button>
                {nameTaken && (
                  <button type="button" onClick={() => saveCv.mutate(true)}>
                    Overwrite
                  </button>
                )}
              </form>
              {saveCv.isError && <p role="alert">Save failed: {saveCv.error.message}</p>}
              {saved && (
                <ul className="documents" aria-label="Saved files">
                  {saved.documents.map((document) => (
                    <li key={document.format}>
                      <a href={document.url} download>
                        {document.filename}
                      </a>
                    </li>
                  ))}
                </ul>
              )}

              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  saveProfile.mutate();
                }}
              >
                <label htmlFor="profile-name">Save profile as</label>
                <input
                  id="profile-name"
                  value={profileName}
                  placeholder="e.g. alice-backend"
                  onChange={(event) => setProfileName(event.target.value)}
                />
                <button type="submit" disabled={!profileName.trim() || saveProfile.isPending}>
                  Save profile
                </button>
              </form>
              {saveProfile.isError && (
                <p role="alert">Profile save failed: {saveProfile.error.message}</p>
              )}
              {savedProfile && (
                <p className="ok">
                  Saved as profile <strong>{savedProfile}</strong> with your pinned items.
                </p>
              )}
            </footer>
          </>
        )}
      </div>
    </div>
  );
}
