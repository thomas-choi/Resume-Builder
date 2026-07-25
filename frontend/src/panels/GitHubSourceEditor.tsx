/**
 * The window that shows a staged GitHub document before it is ingested.
 *
 * The text here is the document `/ingest` will hand to the extraction LLM
 * verbatim, so removing a stale repo (or a project someone else wrote) is
 * cheaper here than correcting the profile it would otherwise produce.
 *
 * A *failed* save keeps the window open with the edit intact: closing it would
 * destroy work the server refused to store.
 */

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { saveGithubSource } from "../lib/api";
import type { GitHubSourceSaved } from "../lib/types";

/** Byte size of the draft, as the server measures it (UTF-8, not code units). */
function byteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

function formatSize(bytes: number): string {
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

interface Props {
  runId: string;
  username: string;
  /** The last text known to be on the server — what Discard falls back to. */
  rawText: string;
  repoCount: number;
  /** Called with the saved text once the server has it. */
  onSaved: (saved: GitHubSourceSaved, rawText: string) => void;
  onDiscard: () => void;
}

export function GitHubSourceEditor({
  runId,
  username,
  rawText,
  repoCount,
  onSaved,
  onDiscard,
}: Props) {
  const [draft, setDraft] = useState(rawText);

  const mutation = useMutation<GitHubSourceSaved, Error>({
    mutationFn: () => saveGithubSource(runId, draft),
    onSuccess: (saved) => onSaved(saved, draft),
  });

  const dirty = draft !== rawText;

  return (
    <section className="dialog" role="dialog" aria-label="GitHub data">
      <h3>GitHub data for {username}</h3>
      <p className="muted">
        {repoCount} {repoCount === 1 ? "repository" : "repositories"} ·{" "}
        {formatSize(byteLength(draft))}. This text is exactly what the profile is
        built from — edit it to drop anything that should not count.
      </p>

      <label htmlFor="github-raw-text">GitHub data (editable)</label>
      <textarea
        id="github-raw-text"
        className="code-edit"
        rows={18}
        spellCheck={false}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
      />

      <div className="dialog-actions">
        <button
          type="button"
          disabled={mutation.isPending || !draft.trim()}
          onClick={() => mutation.mutate()}
        >
          {mutation.isPending ? "Saving…" : "Save changes"}
        </button>
        <button type="button" onClick={onDiscard}>
          Discard
        </button>
        {dirty && !mutation.isPending && (
          <span className="muted">Unsaved changes</span>
        )}
      </div>

      {mutation.isError && (
        <p role="alert">Could not save the GitHub data: {mutation.error.message}</p>
      )}
    </section>
  );
}
