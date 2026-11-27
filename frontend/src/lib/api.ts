/** Thin fetch wrappers over the FastAPI endpoints (same origin — see main.py). */

import type {
  CareerProfile,
  ChatReply,
  ChatSessionView,
  ProfileChatReply,
  ProfileChatView,
  ProfileSection,
  SavedCvResponse,
  IngestResponse,
  ProfileListResponse,
  ProfileResponse,
  ReviewDecision,
  ReviewRequest,
  TailorResponse,
  UserPublic,
} from "./types";

/**
 * Called when *any* API call comes back `401`. AuthGate registers a handler
 * that clears the query cache and drops to the signed-out screen. A `401` is
 * the one case where erasing loaded data is correct; it is told apart from a
 * network failure (Phase 6.c: a failed *refresh* must keep the data on screen)
 * **by status, not by guesswork** — a transport error never reaches here.
 */
let onUnauthorized: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorized = handler;
}

/** Thrown on a `401` so callers can distinguish it from any other HTTP error. */
export class UnauthorizedError extends Error {
  status = 401 as const;
}

/** Any other non-2xx response, carrying its status so callers can branch on it
 * (VerifyPanel needs `410` to offer "send me a new code"). */
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    // Same-origin credentials so the session cookie rides along on every call
    // (the UI and API share one origin — see main.py).
    response = await fetch(path, { credentials: "same-origin", ...init });
  } catch (error) {
    // `fetch` rejects only on a *transport* failure — connection reset, DNS,
    // proxy hang-up, browser offline — and does so with a bare
    // `TypeError: Failed to fetch`, which reads as a bug in this code. An HTTP
    // error is a resolved response handled below, so naming the difference here
    // is what lets the next report say which one it was without devtools.
    if (error instanceof TypeError) {
      throw new Error(`Could not reach the API (${path}) — is the server running?`);
    }
    // An abort is React Query discarding a superseded request, not a failure.
    throw error;
  }
  if (response.status === 401) {
    // Session gone or never established: drop straight to signed-out. This is
    // deliberate erasure, gated on the 401 status — the network-failure branch
    // above never reaches this point.
    onUnauthorized?.();
    throw new UnauthorizedError("session expired");
  }
  if (!response.ok) {
    // FastAPI puts the reason in `detail`; surface it rather than a bare status.
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      /* non-JSON error body — keep the status line */
    }
    throw new ApiError(response.status, detail);
  }
  // A 204 (change-password, signout) carries no body — `json()` would throw.
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

// --- auth (Phase 7.e) ------------------------------------------------------

/**
 * Who is signed in, or `401`.
 *
 * This one call **bypasses** the global 401 handler: a signed-out `401` here is
 * the normal "show me the sign-in screen" answer, not a mid-session expiry, so
 * it must not trigger the cache-clearing drop-out (which would refetch this and
 * loop). AuthGate reads the thrown `UnauthorizedError` as "render auth screens".
 */
export async function getAuthMe(signal?: AbortSignal): Promise<UserPublic> {
  const response = await fetch("/auth/me", { credentials: "same-origin", signal });
  if (response.status === 401) throw new UnauthorizedError("not authenticated");
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
  return (await response.json()) as UserPublic;
}

export interface SignUpInput {
  firstName: string;
  lastName: string;
  email: string;
  password: string;
}

/** Create an account with a password and sign in immediately (201). */
export function signup(input: SignUpInput): Promise<UserPublic> {
  return request<UserPublic>("/auth/signup", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      first_name: input.firstName,
      last_name: input.lastName,
      email: input.email,
      password: input.password,
    }),
  });
}

/**
 * Sign in with email + password.
 *
 * A `401` here means *bad credentials*, not an expired session, so this call
 * **bypasses** the global 401 handler (which would erase state and show the
 * signed-out screen) and instead surfaces the server's message as an `ApiError`
 * for the sign-in form to display.
 */
export async function signin(email: string, password: string): Promise<UserPublic> {
  const response = await fetch("/auth/signin", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      /* non-JSON error body — keep the status line */
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as UserPublic;
}

/** Change the signed-in account's password (204, rotates the session). */
export function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<void> {
  return request<void>("/auth/change-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
}

/** Revoke the session and clear the cookie. */
export function signout(): Promise<void> {
  return fetch("/auth/signout", { method: "POST", credentials: "same-origin" }).then(
    () => undefined,
  );
}

export interface IngestInput {
  files: File[];
  linkedinExports: File[];
  githubUsername: string;
  /** Sent only when non-empty — a secret in transit, never persisted client-side. */
  githubToken: string;
  freeText: string;
  profileId: string;
  jobId: string;
}

export function ingest(input: IngestInput): Promise<IngestResponse> {
  const form = new FormData();
  input.files.forEach((file) => form.append("cv", file));
  input.linkedinExports.forEach((file) => form.append("linkedin_export", file));
  if (input.githubUsername) form.append("github_username", input.githubUsername);
  if (input.githubToken.trim()) form.append("github_token", input.githubToken.trim());
  if (input.freeText.trim()) form.append("free_text", input.freeText);
  if (input.profileId) form.append("profile_id", input.profileId);
  form.append("job_id", input.jobId);
  return request<IngestResponse>("/ingest", { method: "POST", body: form });
}

/**
 * Fetch a stored profile.
 *
 * `signal` is the one React Query hands its query function: forwarding it means
 * a superseded or unmounted request is *cancelled* rather than left to land and
 * be reported as a failure.
 */
export function getProfile(
  profileId: string,
  signal?: AbortSignal,
): Promise<ProfileResponse> {
  return request<ProfileResponse>(`/profile/${encodeURIComponent(profileId)}`, { signal });
}

/** List the signed-in user's profiles (newest first) for the profile picker. */
export function listProfiles(signal?: AbortSignal): Promise<ProfileListResponse> {
  return request<ProfileListResponse>("/profiles", { signal });
}

/** Save an edited profile as a new version (conflict resolution included). */
export function putProfile(
  profileId: string,
  profile: CareerProfile,
): Promise<{ profile_id: string; version: number }> {
  return request(`/profile/${encodeURIComponent(profileId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(profile),
  });
}

export interface TailorInput {
  profileId: string;
  jobPost: string;
  render: boolean;
  coverLetter: boolean;
}

export function tailor(input: TailorInput): Promise<TailorResponse> {
  return request<TailorResponse>("/tailor", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      profile_id: input.profileId,
      job_post: input.jobPost,
      render: input.render,
      cover_letter: input.coverLetter,
    }),
  });
}

export function getReview(
  tailorId: string,
  signal?: AbortSignal,
): Promise<ReviewRequest> {
  return request<ReviewRequest>(`/tailor/${encodeURIComponent(tailorId)}/review`, {
    signal,
  });
}

/** Resume the paused run: unapproved items are dropped from the CV server-side. */
export function resumeTailor(
  tailorId: string,
  decision: ReviewDecision,
): Promise<TailorResponse> {
  return request<TailorResponse>(`/tailor/${encodeURIComponent(tailorId)}/resume`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(decision),
  });
}

function chatPath(tailorId: string, suffix = ""): string {
  return `/tailor/${encodeURIComponent(tailorId)}/chat${suffix}`;
}

function postJson<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** Open (or start) the CV chat for a tailoring run. */
export function getChat(tailorId: string, signal?: AbortSignal): Promise<ChatSessionView> {
  return request<ChatSessionView>(chatPath(tailorId), { signal });
}

/** Send one chat message; the server applies the edits and re-validates. */
export function sendChat(tailorId: string, message: string): Promise<ChatReply> {
  return postJson<ChatReply>(chatPath(tailorId), { message });
}

/** Restore the draft and pins from before the last change. */
export function undoChat(tailorId: string): Promise<ChatSessionView> {
  return postJson<ChatSessionView>(chatPath(tailorId, "/undo"));
}

export interface SaveCvInput {
  filename: string;
  approveFlagged: boolean;
  overwrite: boolean;
}

/** Render the chat's current draft as `<filename>.docx` (+ `.pdf`). */
export function saveChatCv(tailorId: string, input: SaveCvInput): Promise<SavedCvResponse> {
  return postJson<SavedCvResponse>(chatPath(tailorId, "/save-cv"), {
    filename: input.filename,
    approve_flagged: input.approveFlagged,
    overwrite: input.overwrite,
  });
}

/** Save the source profile with the chat's pins as a new profile id. */
export function saveChatProfile(
  tailorId: string,
  profileId: string,
): Promise<{ profile_id: string; version: number }> {
  return postJson(chatPath(tailorId, "/save-profile"), { profile_id: profileId });
}

// --- Profile chat (Phase 11) ----------------------------------------------------

function profileChatPath(profileId: string, suffix = ""): string {
  return `/profile/${encodeURIComponent(profileId)}/chat${suffix}`;
}

/** Open (or start) the chat for a profile: its tick selection and history. */
export function getProfileChat(
  profileId: string,
  signal?: AbortSignal,
): Promise<ProfileChatView> {
  return request<ProfileChatView>(profileChatPath(profileId), { signal });
}

/** Send one message; the agent ticks/unticks profile items. */
export function sendProfileChat(profileId: string, message: string): Promise<ProfileChatReply> {
  return postJson<ProfileChatReply>(profileChatPath(profileId), { message });
}

/** Replace the selection by hand (checkboxes) — no LLM call. */
export function putProfileSelection(
  profileId: string,
  excluded: Partial<Record<ProfileSection, string[]>>,
): Promise<ProfileChatView> {
  return request<ProfileChatView>(profileChatPath(profileId, "/selection"), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ excluded }),
  });
}

/** Restore the selection from before the last change. */
export function undoProfileChat(profileId: string): Promise<ProfileChatView> {
  return postJson<ProfileChatView>(profileChatPath(profileId, "/undo"));
}

/** Save only the ticked items as a NEW profile id. */
export function saveProfileSelection(
  profileId: string,
  newProfileId: string,
): Promise<{ profile_id: string; version: number }> {
  return postJson(profileChatPath(profileId, "/save-profile"), { profile_id: newProfileId });
}

/**
 * Subscribe to an ingest run's per-node progress.
 *
 * Returns an unsubscribe function. The stream is opened *before* POST /ingest
 * so no node event is missed (the server creates the queue on either call).
 * `onWarning` receives one line per item the extractor had to skip; the same
 * items come back on the response, so a missed event costs nothing.
 */
export function subscribeToIngest(
  jobId: string,
  onNode: (node: string) => void,
  onDone: () => void,
  onWarning?: (message: string) => void,
): () => void {
  const source = new EventSource(`/ingest/${encodeURIComponent(jobId)}/events`);
  source.addEventListener("node", (event) => onNode((event as MessageEvent).data));
  source.addEventListener("warning", (event) =>
    onWarning?.((event as MessageEvent).data),
  );
  source.addEventListener("done", () => {
    source.close();
    onDone();
  });
  source.onerror = () => {
    source.close();
    onDone();
  };
  return () => source.close();
}
