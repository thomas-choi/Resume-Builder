"""Profile chat (Phase 11): selection applier, graph, session store — LLM mocked."""

import pytest

from src.agents import profile_chat
from src.models.schemas import (
    Experience,
    PinSet,
    ProfileEdit,
    ProfileEditPlan,
    ProfileSelection,
    Project,
    Skill,
)
from src.utils import profile_store
from tests.conftest import TEST_EMAIL, FakeLLM


@pytest.fixture
def profile(sample_profile):
    """sample_profile plus extra items in every section to choose between."""
    sample_profile.experiences.append(
        Experience(
            company="Globex",
            title="Engineer",
            start_date="2010",
            end_date="2014",
            bullets=["Maintained the billing service"],
            source="cv_docx:resume.docx",
        )
    )
    sample_profile.projects.append(
        Project(name="dotfiles", description="Shell config", source="github:alice")
    )
    sample_profile.skills.append(Skill(name="Kafka", category="tool"))
    sample_profile.education = [
        {"degree": "BSc", "school": "State U"},
        {"degree": "MSc", "school": "Tech U"},
    ]
    sample_profile.certifications = ["AWS SAA", "CKA"]
    sample_profile.pinned = PinSet(experiences=["Engineer at Globex"], skills=["Python"])
    return sample_profile


def _apply(profile, *edits, selection=None):
    return profile_chat.apply_edits(profile, selection or ProfileSelection(), list(edits))


# --- identity ----------------------------------------------------------------


def test_item_keys_are_identities_not_positions(profile):
    assert profile_chat.section_keys(profile, "experience") == [
        "Senior Engineer at Acme Corp",
        "Engineer at Globex",
    ]
    assert profile_chat.section_keys(profile, "education") == ["BSc · State U", "MSc · Tech U"]
    assert profile_chat.section_keys(profile, "certification") == ["AWS SAA", "CKA"]


def test_education_without_familiar_fields_keys_by_json():
    assert profile_chat.education_key({"note": "bootcamp"}) == '{"note": "bootcamp"}'


# --- applier -----------------------------------------------------------------


def test_deselect_and_select(profile):
    selection, applied, errors = _apply(
        profile, ProfileEdit(op="deselect", section="project", indices=[1])
    )
    assert errors == []
    assert selection.excluded == {"project": ["dotfiles"]}
    assert applied == ["left out 1 project(s)"]
    selection, _, _ = _apply(
        profile, ProfileEdit(op="select", section="project", indices=[1]), selection=selection
    )
    assert selection.excluded == {}


def test_select_only_unticks_the_rest_of_the_section(profile):
    selection, _, _ = _apply(
        profile, ProfileEdit(op="select_only", section="skill", indices=[2])
    )
    assert selection.excluded == {"skill": ["Python", "PostgreSQL"]}


def test_select_all_and_deselect_all(profile):
    selection, _, _ = _apply(profile, ProfileEdit(op="deselect_all", section="certification"))
    assert selection.excluded == {"certification": ["AWS SAA", "CKA"]}
    selection, _, _ = _apply(
        profile, ProfileEdit(op="select_all", section="certification"), selection=selection
    )
    assert selection.excluded == {}


def test_out_of_range_edit_is_reported_and_the_rest_still_apply(profile):
    selection, applied, errors = _apply(
        profile,
        ProfileEdit(op="deselect", section="experience", indices=[9]),
        ProfileEdit(op="deselect", section="education", indices=[0]),
    )
    assert errors == ["deselect: profile has no experience [9]"]
    assert selection.excluded == {"education": ["BSc · State U"]}
    assert len(applied) == 1


def test_input_selection_is_not_mutated(profile):
    before = ProfileSelection(excluded={"skill": ["Kafka"]})
    _apply(profile, ProfileEdit(op="select_all", section="skill"), selection=before)
    assert before.excluded == {"skill": ["Kafka"]}


def test_normalize_drops_unknown_keys_and_keeps_profile_order(profile):
    selection = profile_chat.normalize(
        profile, {"skill": ["Kafka", "Gone", "Python"], "project": []}
    )
    assert selection.excluded == {"skill": ["Python", "Kafka"]}


# --- subset ------------------------------------------------------------------


def test_subset_keeps_only_ticked_items_and_drops_their_pins(profile):
    selection = ProfileSelection(
        excluded={
            "experience": ["Engineer at Globex"],
            "skill": ["Kafka"],
            "education": ["MSc · Tech U"],
            "certification": ["CKA"],
        }
    )
    subset = profile_chat.subset_profile(profile, selection)
    assert [e.company for e in subset.experiences] == ["Acme Corp"]
    assert [p.name for p in subset.projects] == ["backtester", "dotfiles"]
    assert [s.name for s in subset.skills] == ["Python", "PostgreSQL"]
    assert subset.education == [{"degree": "BSc", "school": "State U"}]
    assert subset.certifications == ["AWS SAA"]
    assert subset.pinned == PinSet(skills=["Python"])  # the Globex pin went with it
    # The source profile is untouched.
    assert len(profile.experiences) == 2
    assert profile.pinned.experiences == ["Engineer at Globex"]


# --- agent prompt -------------------------------------------------------------


def test_plan_edits_prompt_lists_every_section_with_ticks(profile, monkeypatch):
    fake = FakeLLM(ProfileEditPlan(reply="ok"))
    monkeypatch.setattr(profile_chat, "make_llm", lambda model, **kw: fake)
    profile_chat.plan_edits(
        profile, ProfileSelection(excluded={"skill": ["Kafka"]}), [], "only python"
    )
    system, user = fake.calls[0][0][1], fake.calls[0][1][1]
    assert "select_only" in system
    assert "[1] [x] Engineer at Globex (2010 – 2014)" in user
    assert "[2] [ ] Kafka (tool)" in user
    assert "[0] [x] backtester: Open-source distributed backtesting engine [Python]" in user
    assert "[1] [x] MSc · Tech U" in user
    assert "[1] [x] CKA" in user
    assert user.rstrip().endswith("only python")


# --- graph + session ------------------------------------------------------------


@pytest.fixture
def stored(profile, data_dir):
    profile_id, _ = profile_store.save_profile(TEST_EMAIL, profile, "base")
    return profile_id


def _mock_plan(monkeypatch, plan):
    monkeypatch.setattr(profile_chat, "plan_edits", lambda *a, **k: plan)


def test_run_turn_applies_persists_and_undoes(stored, monkeypatch):
    _mock_plan(
        monkeypatch,
        ProfileEditPlan(
            reply="Left out the old job.",
            edits=[
                ProfileEdit(op="deselect", section="experience", indices=[1]),
                ProfileEdit(op="deselect", section="skill", indices=[7]),
            ],
        ),
    )
    session, _, reply = profile_chat.run_turn(TEST_EMAIL, stored, "drop the 2010 job")
    assert session.selection.excluded == {"experience": ["Engineer at Globex"]}
    assert reply.startswith("Left out the old job. Couldn't apply: deselect: profile has no skill")
    assert [t.role for t in session.history] == ["user", "assistant"]

    reloaded, _ = profile_chat.load_session(TEST_EMAIL, stored)
    assert reloaded.selection == session.selection
    assert len(reloaded.undo) == 1

    undone, _ = profile_chat.undo_turn(TEST_EMAIL, stored)
    assert undone.selection.excluded == {}
    with pytest.raises(profile_chat.ProfileChatError):
        profile_chat.undo_turn(TEST_EMAIL, stored)


def test_a_turn_without_changes_pushes_no_undo(stored, monkeypatch):
    _mock_plan(monkeypatch, ProfileEditPlan(reply="You have 2 jobs."))
    session, _, reply = profile_chat.run_turn(TEST_EMAIL, stored, "how many jobs?")
    assert reply == "You have 2 jobs."
    assert session.undo == []


def test_set_selection_by_hand_is_undoable(stored):
    session, _ = profile_chat.set_selection(TEST_EMAIL, stored, {"certification": ["CKA"]})
    assert session.selection.excluded == {"certification": ["CKA"]}
    assert len(session.undo) == 1
    # The same selection again is not a change.
    session, _ = profile_chat.set_selection(TEST_EMAIL, stored, {"certification": ["CKA"]})
    assert len(session.undo) == 1


def test_a_new_profile_version_keeps_choices_for_items_it_still_has(stored, profile):
    profile_chat.set_selection(
        TEST_EMAIL, stored, {"skill": ["Kafka"], "project": ["dotfiles"]}
    )
    profile.projects = profile.projects[:1]  # dotfiles is gone in v2
    profile_store.save_profile(TEST_EMAIL, profile, stored)
    session, _ = profile_chat.load_session(TEST_EMAIL, stored)
    assert session.profile_version == 2
    assert session.selection.excluded == {"skill": ["Kafka"]}


def test_chat_json_is_not_a_profile_version(stored):
    profile_chat.load_session(TEST_EMAIL, stored)
    assert profile_store.chat_path(TEST_EMAIL, stored).exists()
    assert profile_store.list_versions(TEST_EMAIL, stored) == [1]


def test_unknown_profile_raises(data_dir):
    with pytest.raises(FileNotFoundError):
        profile_chat.load_session(TEST_EMAIL, "nope")
