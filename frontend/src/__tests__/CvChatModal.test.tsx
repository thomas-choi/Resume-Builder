/** CV chat (Phase 10): bottom-left dock (turns, undo) and preview pop-up (save-as). */

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import type { ChatSessionView } from "../lib/types";
import { ChatDock, CvChatModal } from "../panels/CvChatModal";
import { TailorPanel } from "../panels/TailorPanel";
import { profileFixture, renderWithClient, tailorFixture } from "./testUtils";

function sessionFixture(overrides: Partial<ChatSessionView> = {}): ChatSessionView {
  const cv = tailorFixture().tailored_cv;
  return {
    tailor_id: "t-1",
    profile_id: "alice",
    profile_version: 1,
    draft: { ...cv, highlighted_skills: ["Python"] },
    pins: { experiences: ["Senior Engineer at Acme Corp"], projects: [], skills: [] },
    validation: { passed: true, needs_review: false, flags: [] },
    history: [],
    can_undo: false,
    ...overrides,
  };
}

describe("CvChatModal", () => {
  afterEach(() => vi.restoreAllMocks());

  it("previews the draft with pinned and flagged marks", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(
      sessionFixture({
        validation: {
          passed: false,
          needs_review: true,
          flags: [
            { item: "Ran a team of 40 engineers", kind: "bullet", reason: "x", similarity: 0.2 },
          ],
        },
      }),
    );
    renderWithClient(<CvChatModal tailorId="t-1" onClose={() => {}} />);

    const preview = await screen.findByRole("article", { name: "CV preview" });
    expect(within(preview).getByText("Senior Backend Engineer")).toBeInTheDocument();
    expect(within(preview).getByTitle("Pinned")).toBeInTheDocument();
    expect(within(preview).getByText("Ran a team of 40 engineers").closest("li")).toHaveClass(
      "flagged",
    );
    // A flagged draft offers to approve the flags when saving.
    expect(screen.getByLabelText(/Approve 1 flagged claim/)).toBeInTheDocument();
  });

  it("saves the CV under the typed name and offers overwrite when it exists", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(sessionFixture());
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
    renderWithClient(<CvChatModal tailorId="t-1" onClose={() => {}} />);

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

  it("saves the profile with pins under a new name", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(sessionFixture());
    const save = vi
      .spyOn(api, "saveChatProfile")
      .mockResolvedValue({ profile_id: "alice-backend", version: 1 });
    const onSaved = vi.fn();
    const user = userEvent.setup();
    renderWithClient(
      <CvChatModal tailorId="t-1" onClose={() => {}} onProfileSaved={onSaved} />,
    );

    await user.type(await screen.findByLabelText("Save profile as"), "alice-backend");
    await user.click(screen.getByRole("button", { name: "Save profile" }));

    expect(save).toHaveBeenCalledWith("t-1", "alice-backend");
    expect(await screen.findByText("alice-backend")).toBeInTheDocument();
    expect(onSaved).toHaveBeenCalledWith("alice-backend");
  });

  it("closes on Escape and on the close button", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(sessionFixture());
    const onClose = vi.fn();
    const user = userEvent.setup();
    renderWithClient(<CvChatModal tailorId="t-1" onClose={onClose} />);
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});

describe("ChatDock", () => {
  afterEach(() => vi.restoreAllMocks());

  it("is present but disabled until there is a finished tailoring run", () => {
    const getChat = vi.spyOn(api, "getChat");
    renderWithClient(<ChatDock tailorId={null} onOpenPreview={() => {}} />);
    const dock = screen.getByRole("complementary", { name: "CV chat" });
    expect(within(dock).getByText(/tailor a CV/)).toBeInTheDocument();
    expect(within(dock).getByLabelText("Message")).toBeDisabled();
    expect(within(dock).getByRole("button", { name: "Send" })).toBeDisabled();
    expect(getChat).not.toHaveBeenCalled();
  });

  it("collapses to its header and expands again", async () => {
    const user = userEvent.setup();
    renderWithClient(<ChatDock tailorId={null} onOpenPreview={() => {}} />);
    await user.click(screen.getByRole("button", { name: "Collapse chat" }));
    expect(screen.queryByLabelText("Message")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Expand chat" }));
    expect(screen.getByLabelText("Message")).toBeInTheDocument();
  });

  it("sends a message, shows the reply and the updated draft, then undoes", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(sessionFixture());
    const send = vi.spyOn(api, "sendChat").mockResolvedValue({
      ...sessionFixture({
        draft: { ...sessionFixture().draft, headline: "Data Engineer" },
        history: [
          { role: "user", content: "retitle", at: "2026-11-26T00:00:00Z" },
          { role: "assistant", content: "Retitled.", at: "2026-11-26T00:00:01Z" },
        ],
        can_undo: true,
      }),
      reply: "Retitled.",
    });
    const undo = vi.spyOn(api, "undoChat").mockResolvedValue(sessionFixture());
    const user = userEvent.setup();
    const onOpenPreview = vi.fn();
    renderWithClient(
      <>
        <ChatDock tailorId="t-1" onOpenPreview={onOpenPreview} />
        <CvChatModal tailorId="t-1" onClose={() => {}} />
      </>,
    );

    // The box stays disabled until the session has loaded.
    await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
    await user.type(screen.getByLabelText("Message"), "retitle");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(send).toHaveBeenCalledWith("t-1", "retitle");
    const log = screen.getByRole("list", { name: "Conversation" });
    expect(await within(log).findByText("Retitled.")).toBeInTheDocument();
    // The pop-up shares the session, so the preview redraws without a refetch.
    expect(screen.getByText("Data Engineer")).toBeInTheDocument();
    expect(onOpenPreview).toHaveBeenCalled();
    expect(screen.getByLabelText("Message")).toHaveValue("");

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(undo).toHaveBeenCalledWith("t-1");
    expect(await screen.findByText("Senior Backend Engineer")).toBeInTheDocument();
  });

});

describe("TailorPanel → chat", () => {
  afterEach(() => vi.restoreAllMocks());

  it("reports each result and offers the chat only when no review is pending", async () => {
    vi.spyOn(api, "getProfile").mockResolvedValue({
      profile_id: "alice",
      version: 1,
      versions: [1],
      profile: profileFixture(),
    });
    const finished = tailorFixture({ review_required: false, review: null });
    const tailor = vi
      .spyOn(api, "tailor")
      .mockResolvedValueOnce(tailorFixture())
      .mockResolvedValueOnce(finished);
    const onTailored = vi.fn();
    const onOpenChat = vi.fn();
    const user = userEvent.setup();
    renderWithClient(
      <TailorPanel profileId="alice" onTailored={onTailored} onOpenChat={onOpenChat} />,
    );

    await user.type(screen.getByLabelText("Job post"), "Backend engineer");
    await user.click(screen.getByRole("button", { name: "Tailor CV" }));
    await screen.findAllByText("Senior Backend Engineer");
    expect(screen.queryByRole("button", { name: "Refine with chat" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Tailor CV" }));
    await waitFor(() => expect(tailor).toHaveBeenCalledTimes(2));
    await user.click(await screen.findByRole("button", { name: "Refine with chat" }));
    expect(onOpenChat).toHaveBeenCalledTimes(1);
    expect(onTailored).toHaveBeenLastCalledWith(finished);
  });
});
