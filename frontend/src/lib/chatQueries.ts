/**
 * React Query entries shared by the chat dock and the panels it drives.
 *
 * The dock writes a reply's session into the same cache entry a panel reads,
 * so the Profile checkboxes and the live CV in the Tailor panel redraw the
 * moment a chat turn comes back.
 */

import { useQuery } from "@tanstack/react-query";

import { getChat, getProfileChat } from "./api";
import type { ChatSessionView, ProfileChatView, ProfileSection } from "./types";

export const cvChatKey = (tailorId: string) => ["chat", tailorId];
export const profileChatKey = (profileId: string) => ["profileChat", profileId];

/** The CV chat session for a tailoring run; disabled while there is no run. */
export function useCvChat(tailorId: string | null) {
  return useQuery<ChatSessionView>({
    queryKey: cvChatKey(tailorId ?? ""),
    queryFn: ({ signal }) => getChat(tailorId as string, signal),
    enabled: Boolean(tailorId),
  });
}

/** The profile chat session (tick selection); disabled while no profile is loaded. */
export function useProfileChat(profileId: string | null) {
  return useQuery<ProfileChatView>({
    queryKey: profileChatKey(profileId ?? ""),
    queryFn: ({ signal }) => getProfileChat(profileId as string, signal),
    enabled: Boolean(profileId),
  });
}

/** Whether item `index` of `section` is ticked (ticked unless excluded). */
export function isTicked(view: ProfileChatView, section: ProfileSection, index: number): boolean {
  const key = view.keys[section]?.[index];
  return key === undefined || !(view.excluded[section] ?? []).includes(key);
}

/** The selection with item `index` of `section` set to `ticked`. */
export function withTick(
  view: ProfileChatView,
  section: ProfileSection,
  index: number,
  ticked: boolean,
): ProfileChatView["excluded"] {
  const key = view.keys[section]?.[index];
  const current = view.excluded[section] ?? [];
  if (key === undefined) return view.excluded;
  const next = ticked ? current.filter((k) => k !== key) : [...current.filter((k) => k !== key), key];
  return { ...view.excluded, [section]: next };
}

/** `[ticked, total]` across every section. */
export function tickCounts(view: ProfileChatView): [number, number] {
  let total = 0;
  let excluded = 0;
  for (const [section, keys] of Object.entries(view.keys)) {
    total += keys.length;
    const out = new Set(view.excluded[section as ProfileSection] ?? []);
    excluded += keys.filter((key) => out.has(key)).length;
  }
  return [total - excluded, total];
}
