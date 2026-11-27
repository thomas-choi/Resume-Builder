/**
 * "Save CV as" and "Save profile as" for the live CV in the Tailor panel
 * (moved there from the Phase 10 pop-up).
 *
 * - Save CV as renders the chat's current draft to `<name>.docx` (+ `.pdf`); a
 *   flagged draft needs the person's explicit approval, and an existing name is
 *   only replaced on "Overwrite".
 * - Save profile as stores the source profile with the chat's pins under a new
 *   id; tailoring treats pins as must-includes.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { ApiError, saveChatCv, saveChatProfile } from "../lib/api";
import type { ChatSessionView, SavedCvResponse } from "../lib/types";

export function CvSaveForms({ session }: { session: ChatSessionView }) {
  const queryClient = useQueryClient();
  const tailorId = session.tailor_id;
  const [cvName, setCvName] = useState("");
  const [approveFlagged, setApproveFlagged] = useState(false);
  const [nameTaken, setNameTaken] = useState(false);
  const [saved, setSaved] = useState<SavedCvResponse | null>(null);
  const [profileName, setProfileName] = useState("");

  // A new chat turn makes earlier download links stale.
  const historyLength = session.history.length;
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
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["profiles"] }),
  });

  const flags = session.validation.flags;

  return (
    <div className="cv-save">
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
        <label htmlFor="profile-name">Save profile as (with pins)</label>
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
      {saveProfile.isSuccess && (
        <p className="ok">
          Saved as profile <strong>{saveProfile.data.profile_id}</strong> with your pinned items.
        </p>
      )}
    </div>
  );
}
