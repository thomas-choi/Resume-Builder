"""Profile chat graph (Phase 11): interpret_request -> apply_selection -> compose_reply.

One invocation is one chat turn. As with the CV chat, memory across turns is
the persisted ``chat.json`` session, threaded in as state by the caller — not a
LangGraph checkpointer, which would lose the session on restart.

There is no validation node: the profile chat only ticks and unticks existing
items, so it cannot introduce an unsupported claim.
"""

import logging
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from src.agents import profile_chat
from src.models.schemas import CareerProfile, ChatTurn, ProfileEditPlan, ProfileSelection

logger = logging.getLogger(__name__)


class ProfileChatState(TypedDict, total=False):
    # Inputs
    profile: CareerProfile
    selection: ProfileSelection  # before this turn
    history: list[ChatTurn]
    message: str
    # Produced
    plan: ProfileEditPlan
    new_selection: ProfileSelection
    applied: list[str]
    errors: list[str]
    changed: bool
    reply: str


def interpret_request(state: ProfileChatState) -> ProfileChatState:
    """Turn the person's message into a reply + selection edits (LLM)."""
    # LangSmith: inspect this run's input to see the numbered [x]/[ ] listing.
    plan = profile_chat.plan_edits(
        state["profile"], state["selection"], state.get("history") or [], state["message"]
    )
    logger.debug("profile_chat: plan %s", plan.model_dump_json())
    return {"plan": plan}


def apply_selection(state: ProfileChatState) -> ProfileChatState:
    """Apply the planned edits to a copy of the selection (deterministic)."""
    selection, applied, errors = profile_chat.apply_edits(
        state["profile"], state["selection"], state["plan"].edits
    )
    return {
        "new_selection": selection,
        "applied": applied,
        "errors": errors,
        "changed": selection != state["selection"],
    }


def compose_reply(state: ProfileChatState) -> ProfileChatState:
    """The model's reply plus anything that could not be applied."""
    parts = [state["plan"].reply.strip()]
    if state.get("errors"):
        parts.append("Couldn't apply: " + "; ".join(state["errors"]) + ".")
    return {"reply": " ".join(p for p in parts if p)}


def build_profile_chat_graph():
    """Compile the single-turn profile chat StateGraph (no checkpointer; see module doc)."""
    graph = StateGraph(ProfileChatState)
    graph.add_node("interpret_request", interpret_request)
    graph.add_node("apply_selection", apply_selection)
    graph.add_node("compose_reply", compose_reply)
    graph.add_edge(START, "interpret_request")
    graph.add_edge("interpret_request", "apply_selection")
    graph.add_edge("apply_selection", "compose_reply")
    graph.add_edge("compose_reply", END)
    return graph.compile()
