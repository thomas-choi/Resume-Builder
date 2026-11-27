/**
 * Panel 3 — paste a job post, diff the tailored CV, review flags, download.
 *
 * Once a run is finished (no review pending), the CV shown here is the CV
 * chat's live draft (Phase 11): each chat turn in CV mode redraws it in place,
 * with ★ on pinned items and ⚠ on claims the gate could not trace, and the
 * Save forms below render that draft.
 */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { getProfile, tailor } from "../lib/api";
import { useCvChat } from "../lib/chatQueries";
import { diffExperiences, diffProjects } from "../lib/diff";
import type { ProfileResponse, TailorResponse } from "../lib/types";
import { CvSaveForms } from "./CvSaveForms";
import { ReviewPanel } from "./ReviewPanel";

/** ★ for a pinned item. */
function Pin({ on }: { on: boolean }) {
  return on ? (
    <span className="pin" title="Pinned">
      ★{" "}
    </span>
  ) : null;
}

/** ⚠ for a claim the gate could not trace to the profile. */
function Flag({ on }: { on: boolean }) {
  return on ? (
    <span className="flag" title="Can't be traced to your profile">
      ⚠{" "}
    </span>
  ) : null;
}

interface Props {
  profileId: string | null;
  /** Every new result (tailored or resumed after review) — feeds the chat dock. */
  onTailored?: (result: TailorResponse) => void;
}

export function TailorPanel({ profileId, onTailored }: Props) {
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

  // A run paused for review is not chattable: the chat starts from what
  // survived the review.
  const finished = result && !result.review_required ? result.tailor_id : null;
  const chat = useCvChat(finished);
  const live = chat.data && chat.data.tailor_id === finished ? chat.data : null;

  if (!profileId) {
    return (
      <section className="panel tailor-panel" aria-labelledby="tailor-heading">
        <h2 id="tailor-heading">3 · Tailor</h2>
        <p className="muted">Build or load a profile first.</p>
      </section>
    );
  }

  // What is drawn: the chat's live draft once there is one, else the result.
  const cv = live?.draft ?? result?.tailored_cv;
  const validation = live?.validation ?? result?.validation;
  const pins = live?.pins ?? { experiences: [], projects: [], skills: [] };
  const flagged = new Set(validation?.flags.map((flag) => flag.item) ?? []);
  const lower = (items: string[]) => new Set(items.map((item) => item.toLowerCase()));
  const pinnedProjects = lower(pins.projects);
  const pinnedSkills = lower(pins.skills);
  const edited = Boolean(live?.history.length);

  const diffs =
    cv && validation && profileQuery.data
      ? diffExperiences(profileQuery.data.profile, cv, validation)
      : [];
  const projects =
    cv && validation && profileQuery.data
      ? diffProjects(profileQuery.data.profile, cv, validation)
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

      {result && cv && validation && (
        <>
          {finished && (
            <p className="muted live-note">
              {live
                ? "Live CV — refine it with the chat (bottom-left, CV mode); changes appear here."
                : chat.isError
                  ? `Could not open the CV chat: ${(chat.error as Error).message}`
                  : "Opening the CV chat…"}
            </p>
          )}
          <article className="live-cv" aria-label="Tailored CV">
            <h3>
              <Flag on={flagged.has(cv.headline)} />
              {cv.headline}
            </h3>
            <p>
              <Flag on={flagged.has(cv.summary)} />
              {cv.summary}
            </p>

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
                  <Pin on={pins.experiences.includes(`${diff.title} at ${diff.company}`)} />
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
                        <Pin on={pinnedProjects.has(project.name.toLowerCase())} />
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
            <p aria-label="Skills on the tailored CV">
              {cv.highlighted_skills.length === 0
                ? "—"
                : cv.highlighted_skills.map((skill, index) => (
                    <span key={`${skill}-${index}`} className="skill">
                      {index > 0 && ", "}
                      <Pin on={pinnedSkills.has(skill.toLowerCase())} />
                      <Flag on={flagged.has(skill)} />
                      {skill}
                    </span>
                  ))}
            </p>
          </article>

          {result.review_required && result.review ? (
            <ReviewPanel review={result.review} onResumed={setResult} />
          ) : live && edited ? (
            <p className={validation.passed ? "ok" : "warn"}>
              {validation.passed
                ? "Every claim traces back to your profile."
                : `⚠ ${validation.flags.length} claim(s) can't be traced to your profile — reword or remove them in the chat, or approve them when saving.`}
            </p>
          ) : (
            <p className={validation.passed ? "ok" : "warn"}>
              {validation.passed
                ? "Every claim traces back to your profile."
                : `${validation.flags.length} claim(s) were accepted at review.`}
            </p>
          )}

          {live && <CvSaveForms session={live} />}

          {result.render_skipped && <p className="warn">Not rendered: {result.render_skipped}</p>}
          {result.documents.length > 0 && (
            <>
              <h4>{edited ? "Documents (as first tailored, before chat edits)" : "Documents"}</h4>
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
