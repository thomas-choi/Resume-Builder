/** Sources panel: what gets uploaded, and the live SSE progress. */

import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SourcesPanel } from "../panels/SourcesPanel";
import * as api from "../lib/api";
import { profileFixture, renderWithClient } from "./testUtils";

const ingestResponse = {
  job_id: "ui-1",
  run_id: "ui-1",
  profile_id: "alice",
  version: 1,
  source_errors: [],
  profile: profileFixture(),
};

describe("SourcesPanel", () => {
  beforeEach(() => {
    vi.spyOn(api, "subscribeToIngest").mockImplementation(() => () => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it("will not submit with no source at all", async () => {
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    expect(screen.getByRole("button", { name: "Build profile" })).toBeDisabled();
  });

  it("enables submission once any one source is provided", async () => {
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    expect(screen.getByRole("button", { name: "Build profile" })).toBeEnabled();
  });

  it("sends every filled-in source and reports the new profile", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const onIngested = vi.fn();
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={onIngested} />);

    await user.upload(
      screen.getByLabelText(/CV files/),
      new File(["cv"], "resume.docx", { type: "application/octet-stream" }),
    );
    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.type(screen.getByLabelText(/Anything else/), "Some notes");
    await user.type(screen.getByLabelText(/existing profile/), "alice");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    await waitFor(() => expect(api.ingest).toHaveBeenCalled());
    const input = vi.mocked(api.ingest).mock.calls[0][0];
    expect(input.files.map((file) => file.name)).toEqual(["resume.docx"]);
    expect(input.githubUsername).toBe("octocat");
    expect(input.freeText).toBe("Some notes");
    expect(input.profileId).toBe("alice");
    expect(input.jobId).toBeTruthy();

    expect(await screen.findByText(/ready/)).toBeInTheDocument();
    expect(onIngested).toHaveBeenCalledWith("alice");
  });

  it("accumulates files across separate picks instead of replacing them", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    const picker = screen.getByLabelText(/CV files/);
    await user.upload(picker, new File(["a"], "CV.docx"));
    await user.upload(picker, new File(["b"], "CV.pdf"));

    const staged = screen.getByRole("list", { name: "Staged CV files" });
    expect(staged).toHaveTextContent("CV.docx");
    expect(staged).toHaveTextContent("CV.pdf");

    await user.click(screen.getByRole("button", { name: "Build profile" }));
    await waitFor(() => expect(api.ingest).toHaveBeenCalled());
    expect(
      vi.mocked(api.ingest).mock.calls[0][0].files.map((file) => file.name),
    ).toEqual(["CV.docx", "CV.pdf"]);
  });

  it("removes a staged file, and lets the same file be picked again", async () => {
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    const picker = screen.getByLabelText(/CV files/);
    const file = new File(["a"], "CV.docx");
    await user.upload(picker, file);
    await user.click(screen.getByRole("button", { name: "Remove CV.docx" }));

    expect(screen.queryByRole("list", { name: "Staged CV files" })).toBeNull();
    expect(screen.getByRole("button", { name: "Build profile" })).toBeDisabled();

    // The input was cleared on read, so re-picking it fires `change` again.
    await user.upload(picker, file);
    expect(screen.getByRole("list", { name: "Staged CV files" })).toHaveTextContent(
      "CV.docx",
    );
  });

  it("stages LinkedIn exports the same way", async () => {
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    const picker = screen.getByLabelText(/LinkedIn data export/);
    await user.upload(picker, new File(["a"], "Export.zip"));
    await user.upload(picker, new File(["b"], "Positions.csv"));

    const staged = screen.getByRole("list", { name: "Staged LinkedIn exports" });
    expect(staged).toHaveTextContent("Export.zip");
    expect(staged).toHaveTextContent("Positions.csv");
  });

  it("keeps the GitHub token masked, and omits it when blank", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    const token = screen.getByLabelText("GitHub token (optional)");
    expect(token).toHaveAttribute("type", "password");

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Build profile" }));
    await waitFor(() => expect(api.ingest).toHaveBeenCalled());
    expect(vi.mocked(api.ingest).mock.calls[0][0].githubToken).toBe("");

    await user.type(token, "ghp-secret");
    await user.click(screen.getByRole("button", { name: "Build profile" }));
    await waitFor(() => expect(api.ingest).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.ingest).mock.calls[1][0].githubToken).toBe("ghp-secret");
  });

  it("clears the staged inputs after a successful run, keeping the banner", async () => {
    // Clicking "Build profile" twice must not silently re-ingest the same CVs.
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.upload(screen.getByLabelText(/CV files/), new File(["a"], "CV.docx"));
    await user.upload(
      screen.getByLabelText(/LinkedIn data export/),
      new File(["b"], "Export.zip"),
    );
    await user.type(screen.getByLabelText(/Anything else/), "Some notes");
    await user.type(screen.getByLabelText("GitHub token (optional)"), "ghp-secret");
    await user.type(screen.getByLabelText(/existing profile/), "alice");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    expect(await screen.findByText(/ready/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Staged CV files" })).toBeNull();
    expect(screen.queryByRole("list", { name: "Staged LinkedIn exports" })).toBeNull();
    expect(screen.getByLabelText(/Anything else/)).toHaveValue("");
    expect(screen.getByLabelText("GitHub token (optional)")).toHaveValue("");
    expect(screen.getByLabelText(/existing profile/)).toHaveValue("");
  });

  it("keeps the staged files when the run fails", async () => {
    // Re-picking every file after a 500 is the wrong price for a server error.
    vi.spyOn(api, "ingest").mockRejectedValue(new Error("ingestion failed"));
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.upload(screen.getByLabelText(/CV files/), new File(["a"], "CV.docx"));
    await user.type(screen.getByLabelText(/Anything else/), "Some notes");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("ingestion failed");
    expect(screen.getByRole("list", { name: "Staged CV files" })).toHaveTextContent(
      "CV.docx",
    );
    expect(screen.getByLabelText(/Anything else/)).toHaveValue("Some notes");
  });

  it("keeps the skipped-repo banner after the inputs are cleared", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue({
      ...ingestResponse,
      source_errors: [
        { source: "github:alice", repo: "alice/repo-4", reason: "no tool call" },
      ],
    });
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.upload(screen.getByLabelText(/CV files/), new File(["a"], "CV.docx"));
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    expect(await screen.findByRole("list", { name: "Skipped items" })).toHaveTextContent(
      "alice/repo-4",
    );
    expect(screen.getByText(/1 skipped/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Staged CV files" })).toBeNull();
  });

  it("subscribes to progress before posting, and lists the nodes it hears", async () => {
    let emit: (node: string) => void = () => {};
    vi.spyOn(api, "subscribeToIngest").mockImplementation((_jobId, onNode) => {
      emit = onNode;
      return () => {};
    });
    vi.spyOn(api, "ingest").mockImplementation(async () => {
      emit("extract_source");
      emit("synthesize_profile");
      return ingestResponse;
    });

    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    const progress = await screen.findByRole("list", { name: "Ingestion progress" });
    await waitFor(() =>
      expect(progress).toHaveTextContent("Extracting facts per source"),
    );
    expect(progress).toHaveTextContent("Synthesizing the profile");
  });

  it("names every skipped repo on a partial success", async () => {
    // The bug this guards: a run that lost a whole source rendered as a clean
    // success, which is what made it expensive to find.
    vi.spyOn(api, "ingest").mockResolvedValue({
      ...ingestResponse,
      source_errors: [
        { source: "github:alice", repo: "alice/repo-4", reason: "no tool call" },
        { source: "github:alice", repo: null, reason: "provider exploded" },
      ],
    });
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "alice");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    const list = await screen.findByRole("list", { name: "Skipped items" });
    expect(list).toHaveTextContent("alice/repo-4");
    expect(list).toHaveTextContent("no tool call");
    // A whole-source failure falls back to naming the source.
    expect(list).toHaveTextContent("github:alice");
    expect(list).toHaveTextContent("provider exploded");
    // The success banner must not read as unqualified success.
    expect(await screen.findByText(/2 skipped/)).toBeInTheDocument();
  });

  it("reports nothing skipped on a clean run", async () => {
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "alice");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    expect(await screen.findByText(/ready/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Skipped items" })).toBeNull();
  });

  it("shows skipped repos live while the run is still going", async () => {
    let warn: (message: string) => void = () => {};
    vi.spyOn(api, "subscribeToIngest").mockImplementation(
      (_jobId, _onNode, _onDone, onWarning) => {
        warn = onWarning ?? (() => {});
        return () => {};
      },
    );
    vi.spyOn(api, "ingest").mockImplementation(async () => {
      warn("alice/repo-4: no tool call");
      return ingestResponse;
    });

    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "alice");
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    expect(
      await screen.findByRole("list", { name: "Skipped so far" }),
    ).toHaveTextContent("alice/repo-4: no tool call");
  });

  it("surfaces a rejected upload", async () => {
    vi.spyOn(api, "ingest").mockRejectedValue(
      new Error("unsupported CV file type: .txt"),
    );
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Build profile" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("unsupported CV file type");
  });

  // --- Phase 9: load, review and edit the GitHub source before building -----

  const githubSource = {
    run_id: "ui-gh-1",
    source_id: "github:octocat",
    username: "octocat",
    raw_text: "GitHub profile: octocat\n\n### Repository: octocat/one",
    size_bytes: 44,
    repo_count: 1,
  };

  it("cannot load GitHub without a username", async () => {
    renderWithClient(<SourcesPanel onIngested={() => {}} />);
    expect(screen.getByRole("button", { name: "Load GitHub" })).toBeDisabled();
  });

  it("opens the review window on the loaded document", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.type(screen.getByLabelText("GitHub token (optional)"), "ghp-secret");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));

    expect(await screen.findByRole("dialog", { name: "GitHub data" })).toBeInTheDocument();
    expect(screen.getByLabelText("GitHub data (editable)")).toHaveValue(
      githubSource.raw_text,
    );
    expect(vi.mocked(api.loadGithub).mock.calls[0][0]).toMatchObject({
      username: "octocat",
      token: "ghp-secret",
    });
  });

  it("surfaces a failed load and stages nothing", async () => {
    vi.spyOn(api, "loadGithub").mockRejectedValue(new Error("GitHub said 404"));
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("GitHub said 404");
    expect(screen.queryByRole("dialog", { name: "GitHub data" })).toBeNull();
    expect(screen.queryByTestId("staged-github")).toBeNull();
  });

  it("saves an edit, closes the window and keeps the edited text", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    vi.spyOn(api, "saveGithubSource").mockResolvedValue({
      run_id: "ui-gh-1",
      source_id: "github:octocat",
      size_bytes: 7,
      sha256: "abc",
      repo_count: 0,
    });
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    const box = await screen.findByLabelText("GitHub data (editable)");
    await user.clear(box);
    await user.type(box, "trimmed");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(api.saveGithubSource).toHaveBeenCalledWith("ui-gh-1", "trimmed"),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "GitHub data" })).toBeNull(),
    );
    // Re-opening shows what was saved, not the as-fetched document.
    await user.click(screen.getByRole("button", { name: "View / edit" }));
    expect(await screen.findByLabelText("GitHub data (editable)")).toHaveValue("trimmed");
  });

  it("keeps the window open when the save fails", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    vi.spyOn(api, "saveGithubSource").mockRejectedValue(new Error("disk is full"));
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    const box = await screen.findByLabelText("GitHub data (editable)");
    await user.type(box, " edited");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("disk is full");
    // The edit is still there to retry with — losing it would be the real cost.
    expect(screen.getByLabelText("GitHub data (editable)")).toHaveValue(
      `${githubSource.raw_text} edited`,
    );
  });

  it("discards an edit without calling the API", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    vi.spyOn(api, "saveGithubSource").mockResolvedValue({
      run_id: "ui-gh-1",
      source_id: "github:octocat",
      size_bytes: 1,
      sha256: "abc",
      repo_count: 0,
    });
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    const box = await screen.findByLabelText("GitHub data (editable)");
    await user.type(box, " throwaway");
    await user.click(screen.getByRole("button", { name: "Discard" }));

    expect(screen.queryByRole("dialog", { name: "GitHub data" })).toBeNull();
    expect(api.saveGithubSource).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "View / edit" }));
    expect(await screen.findByLabelText("GitHub data (editable)")).toHaveValue(
      githubSource.raw_text,
    );
  });

  it("will not build while the review window is open", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    await screen.findByRole("dialog", { name: "GitHub data" });
    expect(screen.getByRole("button", { name: "Build profile" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByRole("button", { name: "Build profile" })).toBeEnabled();
  });

  it("ingests the staged run instead of refetching GitHub", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.type(screen.getByLabelText("GitHub token (optional)"), "ghp-secret");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    await user.click(await screen.findByRole("button", { name: "Discard" }));
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    await waitFor(() => expect(api.ingest).toHaveBeenCalled());
    const input = vi.mocked(api.ingest).mock.calls[0][0];
    expect(input.useStagedGithub).toBe(true);
    expect(input.jobId).toBe("ui-gh-1");
    // Spent once the profile is built: the next build must not write into it.
    expect(await screen.findByText(/ready/)).toBeInTheDocument();
    expect(screen.queryByTestId("staged-github")).toBeNull();
  });

  it("removing the staged data falls back to fetching at build time", async () => {
    vi.spyOn(api, "loadGithub").mockResolvedValue(githubSource);
    vi.spyOn(api, "ingest").mockResolvedValue(ingestResponse);
    const user = userEvent.setup();
    renderWithClient(<SourcesPanel onIngested={() => {}} />);

    await user.type(screen.getByLabelText("GitHub username"), "octocat");
    await user.click(screen.getByRole("button", { name: "Load GitHub" }));
    await user.click(await screen.findByRole("button", { name: "Discard" }));
    await user.click(screen.getByRole("button", { name: "Remove" }));
    await user.click(screen.getByRole("button", { name: "Build profile" }));

    await waitFor(() => expect(api.ingest).toHaveBeenCalled());
    const input = vi.mocked(api.ingest).mock.calls[0][0];
    expect(input.useStagedGithub).toBe(false);
    expect(input.githubUsername).toBe("octocat");
  });
});
