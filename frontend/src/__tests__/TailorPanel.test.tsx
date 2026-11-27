/** Tailor panel: the diff view, the review handoff, downloads, and the live chat CV. */

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { TailorPanel } from "../panels/TailorPanel";
import * as api from "../lib/api";
import {
  cvChatFixture,
  profileFixture,
  projectFixture,
  renderWithClient,
  tailorFixture,
} from "./testUtils";

describe("TailorPanel", () => {
  beforeEach(() => {
    vi.spyOn(api, "getProfile").mockResolvedValue({
      profile_id: "alice",
      version: 1,
      versions: [1],
      profile: profileFixture(),
    });
    // Like the server: a new chat starts from the run's own CV and validation.
    vi.spyOn(api, "getChat").mockImplementation(async (tailorId: string) => {
      const run = await vi.mocked(api.tailor).mock.results.at(-1)?.value;
      return cvChatFixture({
        tailor_id: tailorId,
        draft: run.tailored_cv,
        validation: run.validation,
        pins: { experiences: [], projects: [], skills: [] },
      });
    });
  });
  afterEach(() => vi.restoreAllMocks());

  it("asks for a profile before it will tailor anything", () => {
    renderWithClient(<TailorPanel profileId={null} />);
    expect(screen.getByText(/Build or load a profile first/)).toBeInTheDocument();
  });

  it("keeps the tailor button disabled until a job post is pasted", async () => {
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);
    const button = screen.getByRole("button", { name: "Tailor CV" });
    expect(button).toBeDisabled();
    await user.type(screen.getByLabelText("Job post"), "We need a backend engineer");
    expect(button).toBeEnabled();
  });

  it("diffs tailored bullets against the profile and marks flagged ones", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(tailorFixture());
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    expect(await screen.findByText("Senior Backend Engineer")).toBeInTheDocument();
    // Both sides of the diff are on screen, with the flagged bullet labelled...
    expect(
      screen.getAllByText("Built a distributed trading backtester in Python").length,
    ).toBeGreaterThan(1);
    expect(screen.getByText("flagged")).toBeInTheDocument();
    // ...and the profile bullet the tailored CV left out is still shown.
    expect(screen.getByText("— left out —")).toBeInTheDocument();
  });

  it("shows the projects that will be written into the document", async () => {
    // The .docx renders selected_projects between experience and skills; a
    // reviewer must see them before approving it.
    vi.spyOn(api, "getProfile").mockResolvedValue({
      profile_id: "alice",
      version: 1,
      versions: [1],
      profile: profileFixture({
        projects: [projectFixture(), projectFixture({ name: "playbook" })],
      }),
    });
    const result = tailorFixture({ review_required: false, review: null });
    vi.spyOn(api, "tailor").mockResolvedValue({
      ...result,
      tailored_cv: { ...result.tailored_cv, selected_projects: [projectFixture()] },
    });
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    const list = await screen.findByRole("list", { name: "Selected projects" });
    expect(within(list).getByRole("link", { name: "myFinData" })).toHaveAttribute(
      "href",
      "https://github.com/alice/myFinData",
    );
    expect(within(list).getByText("Python, C++")).toBeInTheDocument();
    expect(screen.getByText(/Left out: playbook/)).toBeInTheDocument();
  });

  it("marks a project the validation gate could not trace", async () => {
    const result = tailorFixture({ review_required: false, review: null });
    vi.spyOn(api, "tailor").mockResolvedValue({
      ...result,
      tailored_cv: {
        ...result.tailored_cv,
        selected_projects: [projectFixture({ name: "Invented Project" })],
      },
      validation: {
        passed: false,
        needs_review: true,
        flags: [
          {
            item: "Invented Project",
            kind: "project",
            reason: "Project not present in the career profile",
            similarity: null,
          },
        ],
      },
    });
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    const list = await screen.findByRole("list", { name: "Selected projects" });
    expect(within(list).getByText("flagged")).toBeInTheDocument();
  });

  it("hands a run that needs review to the review panel", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(tailorFixture());
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    expect(await screen.findByText("Review before rendering")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /cv.docx/ })).not.toBeInTheDocument();
  });

  it("shows download links once a clean run has rendered", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(
      tailorFixture({
        review_required: false,
        review: null,
        validation: { passed: true, needs_review: false, flags: [] },
        documents: [
          {
            kind: "cv",
            format: "docx",
            filename: "cv.docx",
            size_bytes: 4096,
            url: "/document/t-1?kind=cv&format=docx",
          },
        ],
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    const link = await screen.findByRole("link", { name: "cv.docx" });
    expect(link).toHaveAttribute("href", "/document/t-1?kind=cv&format=docx");
    expect(screen.getByText(/Every claim traces back/)).toBeInTheDocument();
    expect(screen.queryByText("Review before rendering")).not.toBeInTheDocument();
  });

  it("explains a skipped render", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(
      tailorFixture({
        review_required: false,
        review: null,
        render_skipped: "rendering not requested",
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    expect(await screen.findByText(/Not rendered: rendering not requested/)).toBeInTheDocument();
  });

  it("says the comparison is missing when the profile could not be loaded", async () => {
    // An empty diff table reads as "nothing changed", which is the wrong thing
    // to believe about a CV you are being asked to approve.
    vi.spyOn(api, "getProfile").mockRejectedValue(
      new Error("Could not reach the API (/profile/alice) — is the server running?"),
    );
    vi.spyOn(api, "tailor").mockResolvedValue(
      tailorFixture({ review_required: false, review: null }),
    );
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    const banner = await screen.findByRole("alert");
    expect(banner).toHaveTextContent("Could not load the profile to compare against");
    expect(banner).toHaveTextContent("is the server running?");
    // The tailored CV itself is still shown — only the comparison is missing.
    expect(screen.getByText("Senior Backend Engineer")).toBeInTheDocument();

    await user.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.getProfile).toHaveBeenCalledTimes(2));
  });

  it("surfaces a failed tailoring call", async () => {
    vi.spyOn(api, "tailor").mockRejectedValue(new Error("profile alice not found"));
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("profile alice not found"),
    );
  });

  // --- Live CV (Phase 11) ----------------------------------------------------

  const finishedRun = () =>
    tailorFixture({
      review_required: false,
      review: null,
      validation: { passed: true, needs_review: false, flags: [] },
    });

  async function tailorOnce(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));
  }

  it("draws the chat's live draft with pinned and flagged marks", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(finishedRun());
    vi.mocked(api.getChat).mockResolvedValue(
      cvChatFixture({
        draft: { ...cvChatFixture().draft, headline: "Data Engineer", highlighted_skills: ["Python", "Rust"] },
        validation: {
          passed: false,
          needs_review: true,
          flags: [{ item: "Rust", kind: "skill", reason: "x", similarity: null }],
        },
        history: [{ role: "assistant", content: "Retitled.", at: "2026-11-26T00:00:00Z" }],
      }),
    );
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);
    await tailorOnce(user);

    const cv = await screen.findByRole("article", { name: "Tailored CV" });
    expect(await within(cv).findByText("Data Engineer")).toBeInTheDocument();
    expect(screen.getByText(/Live CV/)).toBeInTheDocument();
    expect(within(cv).getAllByTitle("Pinned").length).toBeGreaterThan(0);
    const skills = within(cv).getByLabelText("Skills on the tailored CV");
    expect(within(skills).getByTitle("Can't be traced to your profile")).toBeInTheDocument();
    expect(screen.getByText(/1 claim\(s\) can't be traced/)).toBeInTheDocument();
    // A flagged draft offers to approve the flags when saving.
    expect(screen.getByLabelText(/Approve 1 flagged claim/)).toBeInTheDocument();
  });

  it("does not open the chat while a review is pending", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(tailorFixture()); // paused for review
    const onTailored = vi.fn();
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" onTailored={onTailored} />);
    await tailorOnce(user);

    await screen.findByText("Review before rendering");
    expect(api.getChat).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Save CV as")).toBeNull();
    expect(onTailored).toHaveBeenCalledWith(tailorFixture());
  });

  it("saves the live CV under the typed name and offers overwrite when it exists", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(finishedRun());
    const save = vi
      .spyOn(api, "saveChatCv")
      .mockRejectedValueOnce(new api.ApiError(409, "a CV named 'Acme' already exists"))
      .mockResolvedValueOnce({
        filename: "Acme",
        documents: [
          {
            kind: "cv",
            format: "docx",
            filename: "Acme.docx",
            size_bytes: 10,
            url: "/document/t-1/saved/Acme.docx",
          },
        ],
      });
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);
    await tailorOnce(user);

    await user.type(await screen.findByLabelText("Save CV as"), "Acme");
    await user.click(screen.getByRole("button", { name: "Save CV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
    expect(save).toHaveBeenLastCalledWith("t-1", {
      filename: "Acme",
      approveFlagged: false,
      overwrite: false,
    });

    await user.click(screen.getByRole("button", { name: "Overwrite" }));
    expect(save).toHaveBeenLastCalledWith("t-1", {
      filename: "Acme",
      approveFlagged: false,
      overwrite: true,
    });
    const link = await screen.findByRole("link", { name: "Acme.docx" });
    expect(link).toHaveAttribute("href", "/document/t-1/saved/Acme.docx");
  });

  it("saves the profile with the chat's pins under a new name", async () => {
    vi.spyOn(api, "tailor").mockResolvedValue(finishedRun());
    const save = vi
      .spyOn(api, "saveChatProfile")
      .mockResolvedValue({ profile_id: "alice-backend", version: 1 });
    const user = userEvent.setup();
    renderWithClient(<TailorPanel profileId="alice" />);
    await tailorOnce(user);

    await user.type(await screen.findByLabelText("Save profile as (with pins)"), "alice-backend");
    await user.click(screen.getByRole("button", { name: "Save profile" }));

    expect(save).toHaveBeenCalledWith("t-1", "alice-backend");
    expect(await screen.findByText("alice-backend")).toBeInTheDocument();
  });
});
