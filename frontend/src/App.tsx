/**
 * Three-panel review UI (design doc §10): sources → profile → tailor.
 *
 * The panels share one piece of state, the active `profile_id`: ingestion
 * produces it, the profile panel edits that profile, and the tailor panel
 * tailors from it.
 *
 * Everything else each panel holds is component-local — staged files, a token,
 * an edited draft, a tailored result — so the two ways of starting over are
 * expressed as remounts rather than as a reset threaded through a dozen
 * `useState`s that would drift as the panels gain fields:
 *
 * - `sessionKey` bumps on "Clear everything" and remounts the whole screen.
 * - The downstream panels are additionally keyed on the active profile, so a
 *   new profile can never be drawn wearing the previous one's headline,
 *   diff or download links.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { listProfiles } from "./lib/api";
import type { TailorResponse } from "./lib/types";
import { ChatDock, CvChatModal } from "./panels/CvChatModal";
import { ProfilePanel } from "./panels/ProfilePanel";
import { SourcesPanel } from "./panels/SourcesPanel";
import { TailorPanel } from "./panels/TailorPanel";
import { TutorialPage } from "./panels/TutorialPage";

type View = "builder" | "tutorial";

export function App() {
  const queryClient = useQueryClient();
  const [profileId, setProfileId] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const [sessionKey, setSessionKey] = useState(0);
  const [view, setView] = useState<View>("builder");
  // The run the chat dock talks about, tagged with the downstream key it was
  // produced under — a new profile or "Clear everything" orphans it.
  const [chatRun, setChatRun] = useState<{
    key: string;
    tailorId: string;
    /** Flagged items a paused run is waiting on; the chat opens once answered. */
    pendingReview: number;
  } | null>(null);
  const [previewOpen, setPreviewOpen] = useState(false);

  // The picker lists the signed-in user's profiles. It is refreshed after an
  // ingest (a newly built profile must appear) via query invalidation.
  const profilesQuery = useQuery({
    queryKey: ["profiles"],
    queryFn: ({ signal }) => listProfiles(signal),
  });
  const profiles = profilesQuery.data?.profiles ?? [];

  // Set the active profile from an ingest, and pull the new id into the picker.
  function activateProfile(id: string) {
    setProfileId(id);
    setSelectedId(id);
    queryClient.invalidateQueries({ queryKey: ["profiles"] });
  }

  function clearEverything() {
    // Destructive: unsaved profile edits, staged uploads and a typed token all
    // go with it.
    const confirmed = window.confirm(
      "Clear everything? Staged files, unsaved profile edits and the tailored CV will be discarded.",
    );
    if (!confirmed) return;
    // Without this the remounted profile panel re-renders the old profile
    // instantly from cache — a "Clear" that leaves the data on screen is worse
    // than none.
    queryClient.clear();
    setProfileId(null);
    setSelectedId("");
    setSessionKey((key) => key + 1);
  }

  const downstreamKey = `${sessionKey}:${profileId ?? ""}`;
  // A run still paused for review is not chattable: the chat starts from what
  // survived the review.
  const currentRun = chatRun?.key === downstreamKey ? chatRun : null;
  const chatTailorId = currentRun && !currentRun.pendingReview ? currentRun.tailorId : null;
  const chatHint = currentRun?.pendingReview
    ? `Your tailored CV has ${currentRun.pendingReview} flagged claim(s) waiting for review. ` +
      "Answer “Review before rendering” in the Tailor panel — the chat opens as soon as you submit."
    : undefined;

  function onTailored(result: TailorResponse) {
    setPreviewOpen(false);
    setChatRun({
      key: downstreamKey,
      tailorId: result.tailor_id,
      pendingReview: result.review_required ? (result.review?.items.length ?? 1) : 0,
    });
  }

  return (
    <div className="app">
      <header>
        <h1>Resume Builder</h1>
        <nav className="tabs">
          <button
            type="button"
            className={view === "builder" ? "tab active" : "tab"}
            onClick={() => setView("builder")}
          >
            Builder
          </button>
          <button
            type="button"
            className={view === "tutorial" ? "tab active" : "tab"}
            onClick={() => setView("tutorial")}
          >
            Tutorial
          </button>
        </nav>
        {view === "builder" && (
        <div className="controls">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (selectedId) setProfileId(selectedId);
            }}
          >
            <label htmlFor="load-profile">Load an existing profile</label>
            <select
              id="load-profile"
              value={selectedId}
              onChange={(event) => setSelectedId(event.target.value)}
            >
              <option value="" disabled>
                {profiles.length ? "Select a profile…" : "No profiles yet"}
              </option>
              {profiles.map((p) => (
                <option key={p.profile_id} value={p.profile_id}>
                  {p.label === p.profile_id ? p.label : `${p.label} — ${p.profile_id}`}
                </option>
              ))}
            </select>
            <button type="submit" disabled={!selectedId}>
              Load
            </button>
          </form>
          <button type="button" onClick={clearEverything}>
            Clear everything
          </button>
        </div>
        )}
        {view === "builder" && profileId && (
          <p className="muted">
            Active profile: <strong>{profileId}</strong>
          </p>
        )}
      </header>
      {view === "tutorial" ? (
        <TutorialPage />
      ) : (
      <main>
        <SourcesPanel key={`sources-${sessionKey}`} onIngested={activateProfile} />
        <ProfilePanel key={`profile-${downstreamKey}`} profileId={profileId} />
        <TailorPanel
          key={`tailor-${downstreamKey}`}
          profileId={profileId}
          onTailored={onTailored}
          onOpenChat={() => setPreviewOpen(true)}
        />
      </main>
      )}
      {view === "builder" && (
        <ChatDock
          tailorId={chatTailorId}
          hint={chatHint}
          onOpenPreview={() => setPreviewOpen(true)}
        />
      )}
      {view === "builder" && previewOpen && chatTailorId && (
        <CvChatModal tailorId={chatTailorId} onClose={() => setPreviewOpen(false)} />
      )}
    </div>
  );
}
