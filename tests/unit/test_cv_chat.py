"""CV chat (Phase 10): edit applier, chat graph and session store — LLMs mocked."""

from types import SimpleNamespace

import pytest

from src.agents import cv_chat, cv_chat_graph, tailoring, validation
from src.models.schemas import (
    ChatSnapshot,
    CVEdit,
    CVEditPlan,
    Experience,
    JobRequirements,
    PinSet,
    Project,
    Skill,
    TailoredCV,
    ValidationResult,
)
from src.utils import document_store, profile_store
from tests.conftest import TEST_EMAIL, FakeLLM


@pytest.fixture
def profile(sample_profile):
    """sample_profile plus a second experience/project/skill to select between."""
    sample_profile.experiences.append(
        Experience(
            company="Globex",
            title="Engineer",
            bullets=["Maintained the billing service"],
            source="cv_docx:resume.docx",
        )
    )
    sample_profile.projects.append(
        Project(name="dotfiles", description="Shell config", source="github:alice")
    )
    sample_profile.skills.append(Skill(name="Kafka", category="tool"))
    return sample_profile


def _draft() -> TailoredCV:
    return TailoredCV(
        headline="Senior Engineer",
        summary="Builds trading systems.",
        selected_experiences=[
            Experience(
                company="Acme Corp",
                title="Senior Engineer",
                bullets=["Built a distributed trading backtester in Python"],
                source="cv_docx:resume.docx",
            )
        ],
        selected_projects=[
            Project(name="backtester", description="engine", source="github:alice")
        ],
        highlighted_skills=["Python"],
    )


def _snapshot(pins: PinSet | None = None) -> ChatSnapshot:
    return ChatSnapshot(
        draft=_draft(), pins=pins or PinSet(), validation=ValidationResult(passed=True)
    )


def _apply(profile, *edits, snapshot=None, requirements=None):
    return cv_chat.apply_edits(profile, requirements, snapshot or _snapshot(), list(edits))


# --- applier -----------------------------------------------------------------


def test_pin_adds_the_profile_item_and_records_the_pin(profile):
    draft, pins, applied, errors = _apply(
        profile, CVEdit(op="pin", target="experience", index=1)
    )
    assert errors == []
    assert pins.experiences == ["Engineer at Globex"]
    assert [e.company for e in draft.selected_experiences] == ["Acme Corp", "Globex"]
    # Copied verbatim from the profile — the applier never invents content.
    assert draft.selected_experiences[1].bullets == ["Maintained the billing service"]
    assert "pinned Engineer at Globex" in applied[0]


def test_unpin_keeps_the_item_on_the_cv(profile):
    snapshot = _snapshot(PinSet(skills=["Python"]))
    draft, pins, _, errors = _apply(
        profile, CVEdit(op="unpin", target="skill", index=0), snapshot=snapshot
    )
    assert errors == []
    assert pins.skills == []
    assert draft.highlighted_skills == ["Python"]


def test_include_is_idempotent(profile):
    draft, _, _, _ = _apply(
        profile,
        CVEdit(op="include", target="skill", index=2),
        CVEdit(op="include", target="skill", index=2),
    )
    assert draft.highlighted_skills == ["Python", "Kafka"]


def test_exclude_removes_a_draft_item_but_refuses_a_pinned_one(profile):
    draft, _, _, errors = _apply(profile, CVEdit(op="exclude", target="project", index=0))
    assert errors == [] and draft.selected_projects == []

    snapshot = _snapshot(PinSet(projects=["backtester"]))
    draft, _, _, errors = _apply(
        profile, CVEdit(op="exclude", target="project", index=0), snapshot=snapshot
    )
    assert len(draft.selected_projects) == 1
    assert "pinned" in errors[0]


def test_text_edits_and_reorder(profile):
    snapshot = _snapshot()
    snapshot.draft.highlighted_skills = ["Python", "PostgreSQL"]
    draft, _, applied, errors = _apply(
        profile,
        CVEdit(op="set_headline", text=" Backend Lead "),
        CVEdit(op="set_summary", text="Short."),
        CVEdit(op="rewrite_bullet", index=0, bullet_index=0, text="Built a Python backtester"),
        CVEdit(op="reorder", target="skill", order=[1, 0]),
        snapshot=snapshot,
    )
    assert errors == []
    assert draft.headline == "Backend Lead"
    assert draft.summary == "Short."
    assert draft.selected_experiences[0].bullets == ["Built a Python backtester"]
    assert draft.highlighted_skills == ["PostgreSQL", "Python"]
    assert len(applied) == 4


def test_bad_edits_are_reported_and_skipped(profile):
    draft, _, applied, errors = _apply(
        profile,
        CVEdit(op="pin", target="experience", index=9),
        CVEdit(op="reorder", target="skill", order=[0, 0]),
        CVEdit(op="rewrite_bullet", index=0, bullet_index=5, text="x"),
        CVEdit(op="set_summary"),
        CVEdit(op="set_headline", text="Still applied"),
    )
    assert len(errors) == 4
    assert applied == ["updated the headline"]
    assert draft.headline == "Still applied"


def test_regenerate_passes_pins_and_instructions_and_restores_dropped_pins(
    profile, monkeypatch
):
    seen = {}

    def fake_tailor(p, requirements, instructions=""):
        seen["pins"] = p.pinned
        seen["instructions"] = instructions
        # The model "forgets" the pinned Globex role.
        return TailoredCV(headline="New", summary="New summary.")

    monkeypatch.setattr(tailoring, "tailor", fake_tailor)
    snapshot = _snapshot(PinSet(experiences=["Engineer at Globex"]))
    draft, _, applied, errors = _apply(
        profile,
        CVEdit(op="regenerate", text="focus on backend"),
        snapshot=snapshot,
        requirements=JobRequirements(title="Backend Engineer"),
    )
    assert errors == []
    assert seen == {"pins": snapshot.pins, "instructions": "focus on backend"}
    assert draft.headline == "New"
    assert [e.company for e in draft.selected_experiences] == ["Globex"]
    assert any("kept pinned items" in a for a in applied)


def test_regenerate_without_requirements_is_an_error(profile):
    _, _, _, errors = _apply(profile, CVEdit(op="regenerate"))
    assert "job requirements" in errors[0]


def test_snapshot_is_not_mutated(profile):
    snapshot = _snapshot()
    _apply(profile, CVEdit(op="set_headline", text="X"), snapshot=snapshot)
    assert snapshot.draft.headline == "Senior Engineer"


# --- agent prompt -------------------------------------------------------------


def test_plan_edits_prompt_numbers_profile_and_draft(profile, monkeypatch):
    fake = FakeLLM(CVEditPlan(reply="ok"))
    monkeypatch.setattr(cv_chat, "make_llm", lambda model, **kw: fake)
    cv_chat.plan_edits(
        profile,
        JobRequirements(title="Backend Engineer"),
        _snapshot(PinSet(skills=["Kafka"])),
        [],
        "pin Kafka",
    )
    system, user = fake.calls[0][0][1], fake.calls[0][1][1]
    assert "regenerate" in system
    assert "JOB: Backend Engineer" in user
    assert "[1] Engineer at Globex" in user
    assert "[2] Kafka ★" in user
    assert "[0.0] Built a distributed trading backtester in Python" in user
    assert user.rstrip().endswith("pin Kafka")


# --- graph -------------------------------------------------------------------


def _run_graph(profile, plan, monkeypatch, snapshot=None, check=None):
    monkeypatch.setattr(cv_chat, "plan_edits", lambda *a, **k: plan)
    calls = []

    def fake_validate(p, cv):
        calls.append(cv)
        return ValidationResult(passed=True)

    monkeypatch.setattr(validation, "validate", fake_validate)
    monkeypatch.setattr(
        validation,
        "check_claim",
        check or (lambda p, claim: SimpleNamespace(supported=True, reason="")),
    )
    state = cv_chat_graph.build_cv_chat_graph().invoke(
        {
            "profile": profile,
            "job_requirements": None,
            "snapshot": snapshot or _snapshot(),
            "history": [],
            "message": "hi",
        }
    )
    return state, calls


def test_graph_question_only_skips_validation(profile, monkeypatch):
    state, calls = _run_graph(profile, CVEditPlan(reply="It has 1 role."), monkeypatch)
    assert state["changed"] is False
    assert calls == []
    assert state["reply"] == "It has 1 role."


def test_graph_pin_only_changes_pins_without_revalidating(profile, monkeypatch):
    snapshot = _snapshot()
    plan = CVEditPlan(reply="Pinned.", edits=[CVEdit(op="pin", target="skill", index=0)])
    state, calls = _run_graph(profile, plan, monkeypatch, snapshot=snapshot)
    assert state["changed"] is True
    assert state["pins"].skills == ["Python"]
    assert calls == []  # Python was already on the draft — content unchanged


def test_graph_flags_an_untraceable_summary_rewrite(profile, monkeypatch):
    plan = CVEditPlan(
        reply="Done.", edits=[CVEdit(op="set_summary", text="Led a team of 50.")]
    )
    state, calls = _run_graph(
        profile,
        plan,
        monkeypatch,
        check=lambda p, claim: SimpleNamespace(supported=False, reason="no team size"),
    )
    assert len(calls) == 1
    assert state["validation"].needs_review
    assert state["validation"].flags[0].kind == "summary"
    assert "can't be traced" in state["reply"]


def test_graph_reports_unappliable_edits(profile, monkeypatch):
    plan = CVEditPlan(
        reply="Removed it.", edits=[CVEdit(op="exclude", target="project", index=7)]
    )
    state, _ = _run_graph(profile, plan, monkeypatch)
    assert "Couldn't apply" in state["reply"]
    assert state["changed"] is False


# --- session -----------------------------------------------------------------


def _seed_run(profile, tailor_id="t-chat"):
    profile_id, version = profile_store.save_profile(TEST_EMAIL, profile, "base")
    document_store.save_result(
        TEST_EMAIL,
        tailor_id,
        {
            "profile_id": profile_id,
            "profile_version": version,
            "job_requirements": JobRequirements(title="Backend Engineer").model_dump(),
            "tailored_cv": _draft().model_dump(),
            "validation": ValidationResult(passed=True).model_dump(),
        },
    )
    return tailor_id


def test_session_starts_from_the_tailoring_result(data_dir, profile):
    profile.pinned = PinSet(skills=["Kafka"])
    tailor_id = _seed_run(profile)
    session = cv_chat.load_session(TEST_EMAIL, tailor_id)
    assert session.profile_id == "base" and session.profile_version == 1
    assert session.current.draft.headline == "Senior Engineer"
    assert session.current.pins.skills == ["Kafka"]  # the profile's saved pins
    assert document_store.load_chat(TEST_EMAIL, tailor_id) is not None


def test_session_requires_a_tailoring_result(data_dir):
    with pytest.raises(cv_chat.ChatError):
        cv_chat.load_session(TEST_EMAIL, "nope")


def test_run_turn_persists_history_and_undo(data_dir, profile, monkeypatch):
    tailor_id = _seed_run(profile)
    plan = CVEditPlan(reply="Updated.", edits=[CVEdit(op="set_headline", text="Lead")])
    monkeypatch.setattr(cv_chat, "plan_edits", lambda *a, **k: plan)
    monkeypatch.setattr(validation, "validate", lambda p, cv: ValidationResult(passed=True))
    monkeypatch.setattr(
        validation, "check_claim", lambda p, c: SimpleNamespace(supported=True, reason="")
    )

    session, reply = cv_chat.run_turn(TEST_EMAIL, tailor_id, "make it Lead")
    assert reply == "Updated."
    assert session.current.draft.headline == "Lead"
    assert [t.role for t in session.history] == ["user", "assistant"]
    assert len(session.undo) == 1

    reloaded = cv_chat.load_session(TEST_EMAIL, tailor_id)
    assert reloaded.current.draft.headline == "Lead"

    undone = cv_chat.undo_turn(TEST_EMAIL, tailor_id)
    assert undone.current.draft.headline == "Senior Engineer"
    with pytest.raises(cv_chat.ChatError):
        cv_chat.undo_turn(TEST_EMAIL, tailor_id)


def test_pinned_profile_carries_session_pins(data_dir, profile):
    tailor_id = _seed_run(profile)
    session = cv_chat.load_session(TEST_EMAIL, tailor_id)
    session.current.pins = PinSet(projects=["dotfiles"])
    result = cv_chat.pinned_profile(TEST_EMAIL, session)
    assert result.pinned.projects == ["dotfiles"]
    assert profile_store.load_profile(TEST_EMAIL, "base").pinned.is_empty()
