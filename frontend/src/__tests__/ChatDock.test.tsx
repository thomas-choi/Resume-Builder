/** Chat dock (Phase 11): Profile / CV modes, turns, undo — and the panels it drives. */

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../lib/api";
import { ChatDock } from "../panels/ChatDock";
import { ProfilePanel } from "../panels/ProfilePanel";
import {
  cvChatFixture as sessionFixture,
  profileChatFixture,
  profileFixture,
  renderWithClient,
} from "./testUtils";

const turns = (reply: string) => [
  { role: "user" as const, content: "q", at: "2026-11-26T00:00:00Z" },
  { role: "assistant" as const, content: reply, at: "2026-11-26T00:00:01Z" },
];

describe("ChatDock", () => {
  beforeEach(() => {
    vi.spyOn(api, "getProfileChat").mockResolvedValue(profileChatFixture());
  });
  afterEach(() => vi.restoreAllMocks());

  it("is present but disabled until a profile is loaded", () => {
    const getProfileChat = vi.mocked(api.getProfileChat);
    renderWithClient(<ChatDock profileId={null} tailorId={null} />);
    const dock = screen.getByRole("complementary", { name: "Chat" });
    expect(within(dock).getByText(/Load or build a profile/)).toBeInTheDocument();
    expect(within(dock).getByLabelText("Message")).toBeDisabled();
    expect(within(dock).getByRole("button", { name: "Send" })).toBeDisabled();
    expect(getProfileChat).not.toHaveBeenCalled();
  });

  it("collapses to its header and expands again", async () => {
    const user = userEvent.setup();
    renderWithClient(<ChatDock profileId={null} tailorId={null} />);
    await user.click(screen.getByRole("button", { name: "Collapse chat" }));
    expect(screen.queryByLabelText("Message")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Expand chat" }));
    expect(screen.getByLabelText("Message")).toBeInTheDocument();
  });

  it("works on the profile before any tailoring run, ticking items in the Profile panel", async () => {
    vi.spyOn(api, "getProfile").mockResolvedValue({
      profile_id: "alice",
      version: 2,
      versions: [1, 2],
      profile: profileFixture(),
    });
    const send = vi.spyOn(api, "sendProfileChat").mockResolvedValue({
      ...profileChatFixture({
        excluded: { skill: ["Python"] },
        history: turns("Left out Python."),
        can_undo: true,
      }),
      reply: "Left out Python.",
    });
    const undo = vi.spyOn(api, "undoProfileChat").mockResolvedValue(profileChatFixture());
    const user = userEvent.setup();
    renderWithClient(
      <>
        <ProfilePanel profileId="alice" />
        <ChatDock profileId="alice" tailorId={null} />
      </>,
    );

    expect(screen.getByRole("button", { name: "Profile" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    const python = await screen.findByRole("checkbox", { name: "Keep Python" });
    expect(python).toBeChecked();
    await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());

    await user.type(screen.getByLabelText("Message"), "drop python");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(send).toHaveBeenCalledWith("alice", "drop python");
    const log = screen.getByRole("list", { name: "Conversation" });
    expect(await within(log).findByText("Left out Python.")).toBeInTheDocument();
    // The panel shares the session, so the checkbox redraws without a refetch.
    expect(python).not.toBeChecked();

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(undo).toHaveBeenCalledWith("alice");
    await waitFor(() => expect(python).toBeChecked());
  });

  it("switches to CV mode when a run arrives, and back to the profile on request", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(
      sessionFixture({ history: turns("CV reply.") }),
    );
    vi.mocked(api.getProfileChat).mockResolvedValue(
      profileChatFixture({ history: turns("Profile reply.") }),
    );
    const user = userEvent.setup();
    renderWithClient(<ChatDock profileId="alice" tailorId="t-1" />);

    expect(screen.getByRole("button", { name: "CV" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("CV reply.")).toBeInTheDocument();
    expect(screen.queryByText("Profile reply.")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Profile" }));
    expect(await screen.findByText("Profile reply.")).toBeInTheDocument();
    expect(screen.queryByText("CV reply.")).toBeNull();
  });

  it("says why CV mode is off while a review is pending", () => {
    renderWithClient(
      <ChatDock profileId="alice" tailorId={null} hint="2 flagged claim(s) waiting for review" />,
    );
    expect(screen.getByRole("button", { name: "CV" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("status")).toHaveTextContent(/waiting for review/);
    expect(screen.getByLabelText("Message")).toBeDisabled();
  });

  it("sends a CV message and undoes it", async () => {
    vi.spyOn(api, "getChat").mockResolvedValue(sessionFixture());
    const send = vi.spyOn(api, "sendChat").mockResolvedValue({
      ...sessionFixture({ history: turns("Retitled."), can_undo: true }),
      reply: "Retitled.",
    });
    const undo = vi.spyOn(api, "undoChat").mockResolvedValue(sessionFixture());
    const user = userEvent.setup();
    renderWithClient(<ChatDock profileId="alice" tailorId="t-1" />);

    await waitFor(() => expect(screen.getByLabelText("Message")).toBeEnabled());
    await user.type(screen.getByLabelText("Message"), "retitle");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(send).toHaveBeenCalledWith("t-1", "retitle");
    expect(await screen.findByText("Retitled.")).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("");

    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(undo).toHaveBeenCalledWith("t-1");
    await waitFor(() => expect(screen.getByRole("button", { name: "Undo" })).toBeDisabled());
  });
});
