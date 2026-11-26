"""CV chat graph (Phase 10): interpret_request -> apply_edits -> validate_draft -> compose_reply.

One graph invocation is one chat turn. Memory across turns is the persisted
``chat.json`` session (history, draft, pins, undo), which the caller threads in
as state — deliberately **not** a LangGraph checkpointer: the in-process
`MemorySaver` loses everything on restart (the very weakness the tailoring
graph's review checkpoint documents), and a chat someone spent twenty minutes
on must not vanish with a container redeploy.
"""

import logging
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from src.agents import cv_chat, validation
from src.models.schemas import (
    CareerProfile,
    ChatSnapshot,
    ChatTurn,
    CVEditPlan,
    JobRequirements,
    PinSet,
    TailoredCV,
    ValidationFlag,
    ValidationResult,
)

logger = logging.getLogger(__name__)


class CVChatState(TypedDict, total=False):
    # Inputs
    profile: CareerProfile
    job_requirements: JobRequirements | None
    snapshot: ChatSnapshot  # draft + pins + validation before this turn
    history: list[ChatTurn]
    message: str
    # Produced
    plan: CVEditPlan
    draft: TailoredCV
    pins: PinSet
    applied: list[str]
    errors: list[str]
    changed: bool
    validation: ValidationResult
    reply: str


def interpret_request(state: CVChatState) -> CVChatState:
    """Turn the person's message into a reply + structured edits (LLM)."""
    # LangSmith: inspect this run's input to see the numbered listings the model indexed.
    plan = cv_chat.plan_edits(
        state["profile"],
        state.get("job_requirements"),
        state["snapshot"],
        state.get("history") or [],
        state["message"],
    )
    logger.debug("cv_chat: plan %s", plan.model_dump_json())
    return {"plan": plan}


def apply_edits(state: CVChatState) -> CVChatState:
    """Apply the planned edits to a copy of the draft (deterministic, bar regenerate)."""
    snapshot = state["snapshot"]
    draft, pins, applied, errors = cv_chat.apply_edits(
        state["profile"], state.get("job_requirements"), snapshot, state["plan"].edits
    )
    changed = draft != snapshot.draft or pins != snapshot.pins
    return {
        "draft": draft,
        "pins": pins,
        "applied": applied,
        "errors": errors,
        "changed": changed,
    }


def _check_prose(profile: CareerProfile, kind: str, text: str) -> ValidationFlag | None:
    """LLM-check a reworded headline/summary the base gate does not cover."""
    if not text.strip():
        return None
    check = validation.check_claim(profile, text)
    if check.supported:
        return None
    return ValidationFlag(item=text, kind=kind, reason=check.reason)


def validate_draft(state: CVChatState) -> CVChatState:
    """Re-run the anti-fabrication gate — only when the CV content changed.

    The base gate checks bullets, skills, experiences and projects. The chat
    can also reword the headline and summary, so a headline/summary that this
    turn changed is checked too ("every change is checked").
    """
    snapshot = state["snapshot"]
    draft = state["draft"]
    if draft == snapshot.draft:
        return {"validation": snapshot.validation}
    # LangSmith: a flagged rewrite shows up here as a ValidationFlag.
    result = validation.validate(state["profile"], draft)
    flags = list(result.flags)
    # Prose flags already raised by an earlier turn stay until the text changes.
    for kind, before, after in (
        ("headline", snapshot.draft.headline, draft.headline),
        ("summary", snapshot.draft.summary, draft.summary),
    ):
        if after == before:
            flags.extend(
                f for f in snapshot.validation.flags if f.kind == kind and f.item == after
            )
            continue
        flag = _check_prose(state["profile"], kind, after)
        if flag is not None:
            flags.append(flag)
    return {
        "validation": ValidationResult(
            passed=not flags, flags=flags, needs_review=bool(flags)
        )
    }


def compose_reply(state: CVChatState) -> CVChatState:
    """The model's reply plus what could not be applied and what got flagged."""
    parts = [state["plan"].reply.strip()]
    if state.get("errors"):
        parts.append("Couldn't apply: " + "; ".join(state["errors"]) + ".")
    result = state["validation"]
    if state.get("changed") and result.flags:
        items = ", ".join(f'"{f.item}"' for f in result.flags[:3])
        more = f" and {len(result.flags) - 3} more" if len(result.flags) > 3 else ""
        parts.append(
            f"⚠ {len(result.flags)} claim(s) can't be traced to your profile: "
            f"{items}{more}. Reword or remove them, or approve them when saving."
        )
    return {"reply": " ".join(p for p in parts if p)}


def build_cv_chat_graph():
    """Compile the single-turn CV chat StateGraph (no checkpointer; see module doc)."""
    graph = StateGraph(CVChatState)
    graph.add_node("interpret_request", interpret_request)
    graph.add_node("apply_edits", apply_edits)
    graph.add_node("validate_draft", validate_draft)
    graph.add_node("compose_reply", compose_reply)
    graph.add_edge(START, "interpret_request")
    graph.add_edge("interpret_request", "apply_edits")
    graph.add_edge("apply_edits", "validate_draft")
    graph.add_edge("validate_draft", "compose_reply")
    graph.add_edge("compose_reply", END)
    return graph.compile()
