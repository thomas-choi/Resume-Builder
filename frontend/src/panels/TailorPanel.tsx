/** Panel 3 — paste a job post, diff the tailored CV, review flags, download. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getProfile, tailor } from "../lib/api";
import { diffExperiences, diffProjects } from "../lib/diff";
import type { ProfileResponse, TailorResponse } from "../lib/types";
import { ReviewPanel } from "./ReviewPanel";

interface Props {
  profileId: string | null;
  /** Every new result (tailored or resumed after review) — feeds the chat dock. */
  onTailored?: (result: TailorResponse) => void;
  /** Open the CV chat preview pop-up for the current result. */
  onOpenChat?: () => void;
}

export function TailorPanel({ profileId, onTailored, onOpenChat }: Props) {
  const [jobPost, setJobPost] = useState("");
  const [render, setRender] = useState(true);
  const [coverLetter, setCoverLetter] = useState(false);
  const [result, setResultState] = useState<TailorResponse | null>(null);
  const setResult = (next: TailorResponse) => {
    setResultState(next);
    onTailored?.(next);
  };

  // The diff is against the same profile the server tailored from.
  const profileQuery = useQuery<ProfileResponse>({
    queryKey: ["profile", profileId],
    queryFn: ({ signal }) => getProfile(profileId as string, signal),
    enabled: Boolean(profileId),
  });

  const run = useMutation<TailorResponse, Error>({
    mutationFn: () =>
      tailor({ profileId: profileId as string, jobPost, render, coverLetter }),
    onSuccess: setResult,
  });

  if (!profileId) {
    return (
      <section className="panel tailor-panel" aria-labelledby="tailor-heading">
        <h2 id="tailor-heading">3 · Tailor</h2>
        <p className="muted">Build or load a profile first.</p>
      </section>
    );
  }

  const diffs =
    result && profileQuery.data
      ? diffExperiences(profileQuery.data.profile, result.tailored_cv, result.validation)
      : [];
  const projects =
    result && profileQuery.data
      ? diffProjects(profileQuery.data.profile, result.tailored_cv, result.validation)
      : null;

  return (
    <section className="panel tailor-panel" aria-labelledby="tailor-heading">
      <h2 id="tailor-heading">3 · Tailor</h2>

      <label htmlFor="job-post">Job post</label>
      <textarea
        id="job-post"
        rows={8}
        value={jobPost}
        onChange={(event) => setJobPost(event.target.value)}
        placeholder="Paste the posting here"
      />
      <label>
        <input
          type="checkbox"
          checked={render}
          onChange={(event) => setRender(event.target.checked)}
        />
        Render documents
      </label>
      <label>
        <input
          type="checkbox"
          checked={coverLetter}
          onChange={(event) => setCoverLetter(event.target.checked)}
        />
        Also write a cover letter
      </label>
      <button
        type="button"
        disabled={!jobPost.trim() || run.isPending}
        onClick={() => run.mutate()}
      >
        {run.isPending ? "Tailoring…" : "Tailor CV"}
      </button>
      {run.isError && <p role="alert">Tailoring failed: {run.error.message}</p>}

      {result && (
        <>
          {/* The chat refines a finished CV; a run paused for review must be
              answered first, so the chat starts from what survived it. */}
          {!result.review_required && onOpenChat && (
            <button type="button" onClick={onOpenChat}>
              Refine with chat
            </button>
          )}
          <h3>{result.tailored_cv.headline}</h3>
          <p>{result.tailored_cv.summary}</p>

          {/* Without the profile there is nothing to compare against, and an
              empty table reads as "nothing changed" rather than "the
              comparison is missing" — which is the more dangerous of the two
              when the tailored CV below is about to be approved. */}
          {profileQuery.isError && !profileQuery.data && (
            <p role="alert" className="warn">
              Could not load the profile to compare against:{" "}
              {(profileQuery.error as Error).message}. The tailored CV below is what
              the server produced; the side-by-side comparison is missing.{" "}
              <button type="button" onClick={() => profileQuery.refetch()}>
                Retry
              </button>
            </p>
          )}

          <h4>Bullets — profile vs. tailored</h4>
          {diffs.map((diff) => (
            <div key={diff.key} className="diff">
              <p>
                <strong>{diff.title}</strong> · {diff.company}
              </p>
              <table>
                <thead>
                  <tr>
                    <th scope="col">From your profile</th>
                    <th scope="col">On the tailored CV</th>
                  </tr>
                </thead>
                <tbody>
                  {diff.bullets.map((bullet, index) => (
                    <tr key={index} className={`bullet ${bullet.status}`}>
                      <td>{bullet.original ?? <span className="muted">— nothing close —</span>}</td>
                      <td>
                        {bullet.tailored} <span className="status">{bullet.status}</span>
                      </td>
                    </tr>
                  ))}
                  {diff.dropped.map((bullet, index) => (
                    <tr key={`dropped-${index}`} className="bullet dropped">
                      <td>{bullet}</td>
                      <td className="muted">— left out —</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}

          {/* Between the bullets and the skills — the order the .docx renders
              them in, so this screen matches the document it approves. */}
          {projects && projects.selected.length > 0 && (
            <>
              <h4>Projects on the tailored CV</h4>
              <ul className="entries projects" aria-label="Selected projects">
                {projects.selected.map(({ project, status }, index) => (
                  <li key={`${project.name}-${index}`} className={`project ${status}`}>
                    <p>
                      <strong>
                        {project.url ? (
                          <a href={project.url} target="_blank" rel="noopener noreferrer">
                            {project.name}
                          </a>
                        ) : (
                          project.name
                        )}
                      </strong>{" "}
                      {status === "flagged" && <span className="status">flagged</span>}
                    </p>
                    {project.description && <p>{project.description}</p>}
                    {project.technologies.length > 0 && (
                      <p className="muted">{project.technologies.join(", ")}</p>
                    )}
                  </li>
                ))}
              </ul>
              {projects.dropped.length > 0 && (
                <p className="muted">
                  Left out: {projects.dropped.join(", ")}
                </p>
              )}
            </>
          )}

          <h4>Skills</h4>
          <p>{result.tailored_cv.highlighted_skills.join(", ") || "—"}</p>

          {result.review_required && result.review ? (
            <ReviewPanel review={result.review} onResumed={setResult} />
          ) : (
            <p className={result.validation.passed ? "ok" : "warn"}>
              {result.validation.passed
                ? "Every claim traces back to your profile."
                : `${result.validation.flags.length} claim(s) were accepted at review.`}
            </p>
          )}

          {result.render_skipped && <p className="warn">Not rendered: {result.render_skipped}</p>}
          {result.documents.length > 0 && (
            <>
              <h4>Documents</h4>
              <ul className="documents">
                {result.documents.map((document) => (
                  <li key={`${document.kind}-${document.format}`}>
                    <a href={document.url} download>
                      {document.filename}
                    </a>{" "}
                    <span className="muted">({document.size_bytes} bytes)</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  );
}
