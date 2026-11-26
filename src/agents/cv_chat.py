"""CV chat (Phase 10): refine a tailored CV by conversation.

Two halves:

- **The agent** (`plan_edits`) — one structured-output LLM call that turns the
  person's message into a `CVEditPlan`. It never writes the CV.
- **The applier** (`apply_edits`, `ensure_pins`) — pure, deterministic code that
  applies those index-addressed edits to the draft. Content can only enter the
  draft by being copied from the profile (`include`/`pin`), re-tailored from it
  (`regenerate`), or reworded (`set_*`/`rewrite_bullet`) — and the graph runs
  the existing validation gate after every change, so a reworded claim the
  profile does not support is flagged exactly like a tailoring one.

Session management (`start_session`, `run_turn`, `undo_turn`) persists the chat
to ``chat.json`` via :mod:`src.utils.document_store`, so a session survives a
restart; the graph itself is single-turn and stateless.
"""

import json
import logging
from datetime import datetime, timezone

from src import config
from src.agents import tailoring
from src.agents.llm import make_llm
from src.agents.skills import resolve_skill
from src.chains.prompts import cv_chat_prompt
from src.models.schemas import (
    CareerProfile,
    ChatSession,
    ChatSnapshot,
    ChatTurn,
    CVEdit,
    CVEditPlan,
    Experience,
    JobRequirements,
    PinSet,
    Project,
    TailoredCV,
    ValidationResult,
    experience_key,
)
from src.utils import document_store, profile_store

logger = logging.getLogger(__name__)


class ChatError(Exception):
    """A chat request that cannot be served (no tailoring result, nothing to undo)."""


# --- Prompt rendering --------------------------------------------------------


def _profile_listing(profile: CareerProfile, pins: PinSet) -> str:
    lines = ["EXPERIENCES:"]
    for i, exp in enumerate(profile.experiences):
        star = " ★" if experience_key(exp) in pins.experiences else ""
        dates = " – ".join(d for d in (exp.start_date, exp.end_date) if d)
        lines.append(f"  [{i}] {experience_key(exp)}{f' ({dates})' if dates else ''}{star}")
        lines.extend(f"      - {b}" for b in exp.bullets)
    lines.append("PROJECTS:")
    for i, proj in enumerate(profile.projects):
        star = " ★" if proj.name in pins.projects else ""
        lines.append(f"  [{i}] {proj.name}: {proj.description}{star}")
    lines.append("SKILLS:")
    lines.extend(
        f"  [{i}] {s.name}{' ★' if s.name in pins.skills else ''}"
        for i, s in enumerate(profile.skills)
    )
    return "\n".join(lines)


def _draft_listing(draft: TailoredCV) -> str:
    lines = [f"HEADLINE: {draft.headline}", f"SUMMARY: {draft.summary}", "EXPERIENCES:"]
    for i, exp in enumerate(draft.selected_experiences):
        lines.append(f"  [{i}] {experience_key(exp)}")
        lines.extend(f"      [{i}.{j}] {b}" for j, b in enumerate(exp.bullets))
    lines.append("PROJECTS:")
    lines.extend(f"  [{i}] {p.name}" for i, p in enumerate(draft.selected_projects))
    lines.append("SKILLS:")
    lines.extend(f"  [{i}] {s}" for i, s in enumerate(draft.highlighted_skills))
    return "\n".join(lines)


def _history_text(history: list[ChatTurn]) -> str:
    recent = history[-config.CHAT_HISTORY_TURNS :] if config.CHAT_HISTORY_TURNS > 0 else []
    if not recent:
        return "(none)"
    return "\n".join(f"{turn.role}: {turn.content}" for turn in recent)


def plan_edits(
    profile: CareerProfile,
    requirements: JobRequirements | None,
    snapshot: ChatSnapshot,
    history: list[ChatTurn],
    message: str,
) -> CVEditPlan:
    """Ask the chat model what to change for ``message``.

    Args:
        profile: The profile the CV was tailored from (the source of truth).
        requirements: The parsed job posting, if the run recorded one.
        snapshot: The current draft and pins.
        history: Earlier turns; the most recent `CHAT_HISTORY_TURNS` are sent.
        message: The person's new request.

    Returns:
        The model's reply and edits (not yet applied).
    """
    llm = make_llm(config.CHAT_MODEL).with_structured_output(CVEditPlan)
    return llm.invoke(
        [
            (
                "system",
                cv_chat_prompt.SYSTEM.format(
                    anti_fabrication_skill=resolve_skill("anti-fabrication"),
                ),
            ),
            (
                "user",
                cv_chat_prompt.USER.format(
                    job_title=requirements.title if requirements else "(unknown)",
                    profile_listing=_profile_listing(profile, snapshot.pins),
                    draft_listing=_draft_listing(snapshot.draft),
                    history=_history_text(history),
                    message=message,
                ),
            ),
        ]
    )


# --- Deterministic edit application -----------------------------------------


def _profile_item(profile: CareerProfile, target: str, index: int):
    items = {
        "experience": profile.experiences,
        "project": profile.projects,
        "skill": profile.skills,
    }[target]
    if not 0 <= index < len(items):
        raise IndexError(f"profile has no {target} [{index}]")
    return items[index]


def _draft_list(draft: TailoredCV, target: str) -> list:
    return {
        "experience": draft.selected_experiences,
        "project": draft.selected_projects,
        "skill": draft.highlighted_skills,
    }[target]


def _on_draft(draft: TailoredCV, target: str, item) -> bool:
    if target == "experience":
        key = experience_key(item)
        return any(experience_key(e) == key for e in draft.selected_experiences)
    if target == "project":
        return any(p.name.lower() == item.name.lower() for p in draft.selected_projects)
    return any(s.lower() == item.name.lower() for s in draft.highlighted_skills)


def _add_to_draft(draft: TailoredCV, target: str, item) -> bool:
    """Copy a profile item onto the draft; False if it was already there."""
    if _on_draft(draft, target, item):
        return False
    if target == "experience":
        draft.selected_experiences.append(Experience.model_validate(item.model_dump()))
    elif target == "project":
        draft.selected_projects.append(Project.model_validate(item.model_dump()))
    else:
        draft.highlighted_skills.append(item.name)
    return True


def _pin_key(target: str, item) -> str:
    return experience_key(item) if target == "experience" else item.name


def _pin_list(pins: PinSet, target: str) -> list[str]:
    return {"experience": pins.experiences, "project": pins.projects, "skill": pins.skills}[
        target
    ]


def _draft_pin_key(target: str, item) -> str:
    if target == "experience":
        return experience_key(item)
    return item.name if target == "project" else item


def _require(edit: CVEdit, *fields: str) -> None:
    missing = [f for f in fields if getattr(edit, f) in (None, "")]
    if missing:
        raise ValueError(f"{edit.op} needs {', '.join(missing)}")


def _apply_one(
    edit: CVEdit,
    profile: CareerProfile,
    requirements: JobRequirements | None,
    draft: TailoredCV,
    pins: PinSet,
) -> tuple[TailoredCV, str]:
    """Apply one edit in place (or return a new draft); returns a description."""
    op = edit.op
    if op in ("pin", "unpin", "include"):
        _require(edit, "target", "index")
        item = _profile_item(profile, edit.target, edit.index)
        key = _pin_key(edit.target, item)
        pinned = _pin_list(pins, edit.target)
        if op == "unpin":
            if key in pinned:
                pinned.remove(key)
            return draft, f"unpinned {key}"
        if op == "pin" and key not in pinned:
            pinned.append(key)
        added = _add_to_draft(draft, edit.target, item)
        verb = "pinned" if op == "pin" else "included"
        return draft, f"{verb} {key}" + (" (added to the CV)" if added and op == "pin" else "")
    if op == "exclude":
        _require(edit, "target", "index")
        items = _draft_list(draft, edit.target)
        if not 0 <= edit.index < len(items):
            raise IndexError(f"draft has no {edit.target} [{edit.index}]")
        key = _draft_pin_key(edit.target, items[edit.index])
        if key.lower() in {p.lower() for p in _pin_list(pins, edit.target)}:
            raise ValueError(f"{key} is pinned — unpin it before removing it")
        items.pop(edit.index)
        return draft, f"removed {key}"
    if op == "set_headline":
        _require(edit, "text")
        draft.headline = edit.text.strip()
        return draft, "updated the headline"
    if op == "set_summary":
        _require(edit, "text")
        draft.summary = edit.text.strip()
        return draft, "updated the summary"
    if op == "rewrite_bullet":
        _require(edit, "index", "bullet_index", "text")
        exps = draft.selected_experiences
        if not 0 <= edit.index < len(exps):
            raise IndexError(f"draft has no experience [{edit.index}]")
        bullets = exps[edit.index].bullets
        if not 0 <= edit.bullet_index < len(bullets):
            raise IndexError(f"draft experience [{edit.index}] has no bullet [{edit.bullet_index}]")
        bullets[edit.bullet_index] = edit.text.strip()
        return draft, f"reworded a bullet under {experience_key(exps[edit.index])}"
    if op == "reorder":
        _require(edit, "target")
        items = _draft_list(draft, edit.target)
        if sorted(edit.order) != list(range(len(items))):
            raise ValueError(
                f"reorder of {edit.target}s needs a permutation of 0..{len(items) - 1}"
            )
        items[:] = [items[i] for i in edit.order]
        return draft, f"reordered the {edit.target}s"
    if op == "regenerate":
        if requirements is None:
            raise ValueError("this run has no recorded job requirements to regenerate from")
        pinned_profile = profile.model_copy(update={"pinned": pins})
        new_draft = tailoring.tailor(pinned_profile, requirements, edit.text or "")
        return new_draft, "regenerated the CV"
    raise ValueError(f"unknown edit {op!r}")  # pragma: no cover - Literal-guarded


def ensure_pins(profile: CareerProfile, draft: TailoredCV, pins: PinSet) -> list[str]:
    """Put back any pinned profile item missing from the draft; returns what was added.

    A regenerate is asked to keep pins, but the model's word is not the
    guarantee — this is.
    """
    added: list[str] = []
    for target, items in (
        ("experience", profile.experiences),
        ("project", profile.projects),
        ("skill", profile.skills),
    ):
        pinned = set(_pin_list(pins, target))
        for item in items:
            if _pin_key(target, item) in pinned and _add_to_draft(draft, target, item):
                added.append(_pin_key(target, item))
    return added


def apply_edits(
    profile: CareerProfile,
    requirements: JobRequirements | None,
    snapshot: ChatSnapshot,
    edits: list[CVEdit],
) -> tuple[TailoredCV, PinSet, list[str], list[str]]:
    """Apply edits in order to a copy of the snapshot.

    A failing edit is skipped and reported; the rest still apply.

    Returns:
        ``(draft, pins, applied, errors)`` — descriptions of what changed and
        of each edit that could not be applied.
    """
    draft = snapshot.draft.model_copy(deep=True)
    pins = snapshot.pins.model_copy(deep=True)
    applied: list[str] = []
    errors: list[str] = []
    for edit in edits:
        try:
            draft, description = _apply_one(edit, profile, requirements, draft, pins)
            applied.append(description)
        except (IndexError, ValueError) as exc:
            errors.append(f"{edit.op}: {exc}")
    restored = ensure_pins(profile, draft, pins)
    if restored:
        applied.append("kept pinned items: " + ", ".join(restored))
    return draft, pins, applied, errors


# --- Session management ------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load_context(email: str, session: ChatSession) -> tuple[CareerProfile, JobRequirements | None]:
    profile = profile_store.load_profile(email, session.profile_id, session.profile_version)
    stored = document_store.load_result(email, session.tailor_id) or {}
    raw = stored.get("job_requirements")
    return profile, JobRequirements.model_validate(raw) if raw else None


def load_session(email: str, tailor_id: str) -> ChatSession:
    """The run's chat session, started from its tailoring result if new.

    Raises:
        ChatError: The run has no saved tailoring result (unknown, another
            account's, or still paused before its first result).
    """
    raw = document_store.load_chat(email, tailor_id)
    if raw is not None:
        return ChatSession.model_validate(raw)
    stored = document_store.load_result(email, tailor_id)
    if not stored or not stored.get("tailored_cv"):
        raise ChatError(f"no tailored CV for tailor {tailor_id}")
    profile_id = stored["profile_id"]
    version = stored.get("profile_version") or profile_store.latest_version(email, profile_id)
    profile = profile_store.load_profile(email, profile_id, version)
    session = ChatSession(
        tailor_id=tailor_id,
        profile_id=profile_id,
        profile_version=version,
        current=ChatSnapshot(
            draft=TailoredCV.model_validate(stored["tailored_cv"]),
            # A profile saved with pins brings them into the chat.
            pins=profile.pinned.model_copy(deep=True),
            validation=ValidationResult.model_validate(
                stored.get("validation") or {"passed": True}
            ),
        ),
    )
    document_store.save_chat(email, tailor_id, json.loads(session.model_dump_json()))
    return session


def _save(email: str, session: ChatSession) -> None:
    document_store.save_chat(email, session.tailor_id, json.loads(session.model_dump_json()))


def run_turn(email: str, tailor_id: str, message: str) -> tuple[ChatSession, str]:
    """Run one chat turn through the chat graph and persist the result.

    Returns:
        The updated session and the assistant's reply.
    """
    from src.agents.cv_chat_graph import build_cv_chat_graph  # avoid import cycle

    session = load_session(email, tailor_id)
    profile, requirements = _load_context(email, session)
    state = build_cv_chat_graph().invoke(
        {
            "profile": profile,
            "job_requirements": requirements,
            "snapshot": session.current,
            "history": session.history,
            "message": message,
        }
    )
    if state.get("changed"):
        session.undo.append(session.current)
        session.undo = session.undo[-document_store.CHAT_UNDO_LIMIT :]
        session.current = ChatSnapshot(
            draft=state["draft"], pins=state["pins"], validation=state["validation"]
        )
    reply = state["reply"]
    session.history.append(ChatTurn(role="user", content=message, at=_now()))
    session.history.append(ChatTurn(role="assistant", content=reply, at=_now()))
    _save(email, session)
    return session, reply


def undo_turn(email: str, tailor_id: str) -> ChatSession:
    """Restore the snapshot before the last change.

    Raises:
        ChatError: There is nothing to undo.
    """
    session = load_session(email, tailor_id)
    if not session.undo:
        raise ChatError("nothing to undo")
    session.current = session.undo.pop()
    session.history.append(
        ChatTurn(role="assistant", content="Undid the last change.", at=_now())
    )
    _save(email, session)
    return session


def pinned_profile(email: str, session: ChatSession) -> CareerProfile:
    """The session's source profile carrying the session's pins, for "Save profile as"."""
    profile, _ = _load_context(email, session)
    return profile.model_copy(update={"pinned": session.current.pins.model_copy(deep=True)})
