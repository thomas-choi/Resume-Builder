"""Profile chat (Phase 11): pick which profile items go into a new profile.

Two halves, mirroring :mod:`src.agents.cv_chat`:

- **The agent** (`plan_edits`) — one structured-output LLM call that turns the
  person's message into a `ProfileEditPlan` (tick / untick items).
- **The applier** (`apply_edits`) — pure code that applies those
  index-addressed edits to a `ProfileSelection`.

The selection only ever *removes* items from a copy of the profile
(`subset_profile`); no text is written, so — unlike the CV chat — there is
nothing for the anti-fabrication gate to check.

Session management persists the chat to ``profiles/<id>/chat.json`` via
:mod:`src.utils.profile_store`, so it survives a restart. The session always
works on the profile's latest version; item keys are identities, so a
selection carries across versions.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any

from src import config
from src.agents.llm import make_llm
from src.chains.prompts import profile_chat_prompt
from src.models.schemas import (
    PROFILE_SECTIONS,
    CareerProfile,
    ChatTurn,
    PinSet,
    ProfileChatSession,
    ProfileEdit,
    ProfileEditPlan,
    ProfileSelection,
    experience_key,
)
from src.utils import document_store, profile_store

logger = logging.getLogger(__name__)

# Education entries are free-shaped dicts; these keys (when present) name one.
_EDUCATION_KEYS = ("degree", "field", "field_of_study", "school", "institution", "year")


class ProfileChatError(Exception):
    """A profile chat request that cannot be served (nothing to undo)."""


# --- Item identity -----------------------------------------------------------


def education_key(entry: dict) -> str:
    """Stable identity of an education entry (its familiar fields, else its JSON)."""
    parts = [str(entry[k]) for k in _EDUCATION_KEYS if entry.get(k) not in (None, "")]
    return " · ".join(parts) if parts else json.dumps(entry, sort_keys=True, default=str)


def section_items(profile: CareerProfile, section: str) -> list[Any]:
    """The profile's list for ``section``."""
    return {
        "experience": profile.experiences,
        "project": profile.projects,
        "skill": profile.skills,
        "education": profile.education,
        "certification": profile.certifications,
    }[section]


def item_key(section: str, item: Any) -> str:
    """Identity of one profile item within its section."""
    if section == "experience":
        return experience_key(item)
    if section in ("project", "skill"):
        return item.name
    if section == "education":
        return education_key(item)
    return str(item)


def section_keys(profile: CareerProfile, section: str) -> list[str]:
    """Keys of every item in ``section``, in profile order."""
    return [item_key(section, item) for item in section_items(profile, section)]


# --- Prompt rendering --------------------------------------------------------


def _describe(section: str, item: Any) -> str:
    if section == "experience":
        dates = " – ".join(d for d in (item.start_date, item.end_date or "present") if d)
        return f"{experience_key(item)} ({dates})"
    if section == "project":
        tech = f" [{', '.join(item.technologies)}]" if item.technologies else ""
        return f"{item.name}: {item.description}{tech}"
    if section == "skill":
        return f"{item.name}{f' ({item.category})' if item.category else ''}"
    return item_key(section, item)


def profile_listing(profile: CareerProfile, selection: ProfileSelection) -> str:
    """The numbered, ticked/unticked listing the model indexes into."""
    lines: list[str] = []
    for section in PROFILE_SECTIONS:
        lines.append(f"{section.upper()}S:")
        items = section_items(profile, section)
        if not items:
            lines.append("  (none)")
        for i, item in enumerate(items):
            mark = " " if selection.is_excluded(section, item_key(section, item)) else "x"
            lines.append(f"  [{i}] [{mark}] {_describe(section, item)}")
    return "\n".join(lines)


def _history_text(history: list[ChatTurn]) -> str:
    recent = history[-config.CHAT_HISTORY_TURNS :] if config.CHAT_HISTORY_TURNS > 0 else []
    if not recent:
        return "(none)"
    return "\n".join(f"{turn.role}: {turn.content}" for turn in recent)


def plan_edits(
    profile: CareerProfile,
    selection: ProfileSelection,
    history: list[ChatTurn],
    message: str,
) -> ProfileEditPlan:
    """Ask the chat model which items to tick or untick for ``message``.

    Args:
        profile: The profile being trimmed.
        selection: What is ticked now.
        history: Earlier turns; the most recent `CHAT_HISTORY_TURNS` are sent.
        message: The person's new request.

    Returns:
        The model's reply and edits (not yet applied).
    """
    llm = make_llm(config.CHAT_MODEL).with_structured_output(ProfileEditPlan)
    return llm.invoke(
        [
            ("system", profile_chat_prompt.SYSTEM),
            (
                "user",
                profile_chat_prompt.USER.format(
                    profile_listing=profile_listing(profile, selection),
                    history=_history_text(history),
                    message=message,
                ),
            ),
        ]
    )


# --- Deterministic edit application -----------------------------------------


def _apply_one(edit: ProfileEdit, profile: CareerProfile, excluded: dict[str, set[str]]) -> str:
    keys = section_keys(profile, edit.section)
    if edit.op in ("select_all", "deselect_all"):
        chosen = set(keys)
    else:
        bad = [i for i in edit.indices if not 0 <= i < len(keys)]
        if bad:
            raise IndexError(f"profile has no {edit.section} {bad}")
        chosen = {keys[i] for i in edit.indices}
    current = excluded.setdefault(edit.section, set())
    if edit.op in ("select", "select_all"):
        current -= chosen
        verb = "kept"
    elif edit.op in ("deselect", "deselect_all"):
        current |= chosen
        verb = "left out"
    else:  # select_only
        current |= set(keys) - chosen
        current -= chosen
        return f"kept only {len(chosen)} {edit.section}(s)"
    return f"{verb} {len(chosen)} {edit.section}(s)"


def apply_edits(
    profile: CareerProfile, selection: ProfileSelection, edits: list[ProfileEdit]
) -> tuple[ProfileSelection, list[str], list[str]]:
    """Apply edits in order to a copy of ``selection``.

    A failing edit is skipped and reported; the rest still apply.

    Returns:
        ``(selection, applied, errors)``.
    """
    excluded = {section: set(keys) for section, keys in selection.excluded.items()}
    applied: list[str] = []
    errors: list[str] = []
    for edit in edits:
        try:
            applied.append(_apply_one(edit, profile, excluded))
        except (IndexError, ValueError) as exc:
            errors.append(f"{edit.op}: {exc}")
    return normalize(profile, excluded), applied, errors


def normalize(profile: CareerProfile, excluded: dict[str, Any]) -> ProfileSelection:
    """A selection in profile order, keeping only keys the profile still has.

    Keys of items that no longer exist would make the selection drift from what
    the person sees, so they are dropped.
    """
    result: dict[str, list[str]] = {}
    for section in PROFILE_SECTIONS:
        out = set(excluded.get(section) or ())
        keys = [k for k in dict.fromkeys(section_keys(profile, section)) if k in out]
        if keys:
            result[section] = keys
    return ProfileSelection(excluded=result)


def subset_profile(profile: CareerProfile, selection: ProfileSelection) -> CareerProfile:
    """A copy of ``profile`` with only the ticked items (pins on dropped items go too)."""

    def kept(section: str) -> list:
        return [
            item
            for item in section_items(profile, section)
            if not selection.is_excluded(section, item_key(section, item))
        ]

    experiences = kept("experience")
    projects = kept("project")
    skills = kept("skill")
    live = {
        "experiences": {experience_key(e) for e in experiences},
        "projects": {p.name for p in projects},
        "skills": {s.name for s in skills},
    }
    pins = PinSet(
        **{field: [k for k in getattr(profile.pinned, field) if k in keys] for field, keys in live.items()}
    )
    return profile.model_copy(
        deep=True,
        update={
            "experiences": [e.model_copy(deep=True) for e in experiences],
            "projects": [p.model_copy(deep=True) for p in projects],
            "skills": [s.model_copy(deep=True) for s in skills],
            "education": [dict(e) for e in kept("education")],
            "certifications": list(kept("certification")),
            "pinned": pins,
        },
    )


# --- Session management ------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _save(email: str, session: ProfileChatSession) -> None:
    profile_store.save_chat(email, session.profile_id, json.loads(session.model_dump_json()))


def load_session(email: str, profile_id: str) -> tuple[ProfileChatSession, CareerProfile]:
    """The profile's chat session (started if new) and its latest profile.

    Raises:
        FileNotFoundError: The profile does not exist under this account.
    """
    profile = profile_store.load_profile(email, profile_id)
    version = profile_store.latest_version(email, profile_id)
    raw = profile_store.load_chat(email, profile_id)
    if raw is None:
        session = ProfileChatSession(profile_id=profile_id, profile_version=version)
        _save(email, session)
        return session, profile
    session = ProfileChatSession.model_validate(raw)
    if session.profile_version != version:
        # A new version was saved: keep the choices for items it still has.
        session.profile_version = version
        session.selection = normalize(profile, session.selection.excluded)
        _save(email, session)
    return session, profile


def _push_undo(session: ProfileChatSession) -> None:
    session.undo.append(session.selection)
    session.undo = session.undo[-document_store.CHAT_UNDO_LIMIT :]


def run_turn(email: str, profile_id: str, message: str) -> tuple[ProfileChatSession, CareerProfile, str]:
    """Run one chat turn through the profile chat graph and persist the result.

    Returns:
        The updated session, the profile it is about, and the assistant's reply.
    """
    from src.agents.profile_chat_graph import build_profile_chat_graph  # avoid cycle

    session, profile = load_session(email, profile_id)
    state = build_profile_chat_graph().invoke(
        {
            "profile": profile,
            "selection": session.selection,
            "history": session.history,
            "message": message,
        }
    )
    if state.get("changed"):
        _push_undo(session)
        session.selection = state["new_selection"]
    reply = state["reply"]
    session.history.append(ChatTurn(role="user", content=message, at=_now()))
    session.history.append(ChatTurn(role="assistant", content=reply, at=_now()))
    _save(email, session)
    return session, profile, reply


def set_selection(
    email: str, profile_id: str, excluded: dict[str, list[str]]
) -> tuple[ProfileChatSession, CareerProfile]:
    """Replace the selection by hand (checkboxes); undoable like a chat turn."""
    session, profile = load_session(email, profile_id)
    selection = normalize(profile, excluded)
    if selection != session.selection:
        _push_undo(session)
        session.selection = selection
        _save(email, session)
    return session, profile


def undo_turn(email: str, profile_id: str) -> tuple[ProfileChatSession, CareerProfile]:
    """Restore the selection before the last change.

    Raises:
        ProfileChatError: There is nothing to undo.
    """
    session, profile = load_session(email, profile_id)
    if not session.undo:
        raise ProfileChatError("nothing to undo")
    session.selection = normalize(profile, session.undo.pop().excluded)
    session.history.append(
        ChatTurn(role="assistant", content="Undid the last change.", at=_now())
    )
    _save(email, session)
    return session, profile
