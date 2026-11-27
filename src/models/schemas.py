"""Pydantic schemas shared across the ingestion and tailoring pipelines.

Mirrors TECHNICAL-DESIGN.md §4 (CareerProfile), §6 (JobRequirements),
§7 (TailoredCV), plus ValidationResult and conflict surfacing.

Extraction-facing models coerce `null` to an empty value on the fields the
extractor may legitimately omit: the anti-fabrication skill tells the model to
leave absent fields empty rather than invent them, so the schema — not the
skill — is what yields. Models that are not LLM-extraction targets
(`TailoredCV`, `ValidationFlag`, `ValidationResult`, `CoverLetter`) stay
strict, because a `null` there is a real bug.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, EmailStr, Field


def _blank_if_none(v: Any) -> Any:
    """Coerce an extractor-emitted `null` into an empty string."""
    return "" if v is None else v


def _empty_if_none(v: Any) -> Any:
    """Coerce an extractor-emitted `null` into an empty list."""
    return [] if v is None else v


NullableStr = Annotated[str, BeforeValidator(_blank_if_none)]
NullableList = Annotated[list[str], BeforeValidator(_empty_if_none)]


class SourceDocument(BaseModel):
    """Normalized raw input from one career source, before any LLM sees it."""

    id: str
    source_type: str  # "cv_docx" | "cv_pdf" | "github" | "free_text" | "linkedin"
    raw_text: str
    structured_fields: dict | None = None
    stored_path: str | None = None  # archived raw file under data/sources/{run_id}/


class Experience(BaseModel):
    company: NullableStr
    title: NullableStr
    start_date: str | None = None
    end_date: str | None = None
    location: str | None = None
    # verbatim-ish, not embellished
    bullets: NullableList = Field(default_factory=list)
    source: NullableStr  # source document id, e.g. "cv_docx:resume.docx"


class Project(BaseModel):
    name: NullableStr
    description: NullableStr = ""  # GitHub repos often have none
    technologies: NullableList = Field(default_factory=list)
    role: str | None = None
    url: str | None = None
    source: NullableStr


class Skill(BaseModel):
    name: NullableStr
    category: NullableStr  # "language" | "framework" | "domain" | "tool"
    evidence_count: int = 1  # how many sources/repos/roles support this


class Conflict(BaseModel):
    """A cross-source disagreement surfaced to the user, never silently resolved.

    `resolution` stays `None` until a person picks a value in the review UI and
    saves the profile (Phase 4). Resolved conflicts are kept, not deleted: the
    record of who-said-what and what was chosen is the point.
    """

    field: str  # e.g. "experience.start_date"
    description: str
    values: dict[str, str]  # source doc id -> conflicting value
    resolution: str | None = None  # the value the person chose, if they have


class SourceExtraction(BaseModel):
    """Structured output of the per-source extraction agent."""

    name: str | None = None
    headline: str | None = None
    contact: dict[str, str] = Field(default_factory=dict)
    experiences: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[dict] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)


class PinSet(BaseModel):
    """Profile items the person marked as important (Phase 10, CV chat).

    Keyed by item identity rather than list position, so a pin survives a
    re-ordered or re-synthesized profile: experiences by ``"<title> at
    <company>"`` (see :func:`experience_key`), projects and skills by name.
    Tailoring treats every pinned item as a must-include.
    """

    experiences: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        """Whether nothing is pinned."""
        return not (self.experiences or self.projects or self.skills)


def experience_key(experience: "Experience") -> str:
    """Stable identity of an experience for pinning: ``"<title> at <company>"``."""
    return f"{experience.title} at {experience.company}"


class CareerProfile(BaseModel):
    name: str
    headline: str | None = None
    contact: dict[str, str] = Field(default_factory=dict)
    experiences: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[dict] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    summary_narrative: str = ""  # 2-3 paragraph human-readable synthesis
    raw_source_map: dict[str, str] = Field(default_factory=dict)  # claim -> source doc id
    conflicts: list[Conflict] = Field(default_factory=list)
    # Set only by a person (CV chat "Save profile as"), never by an LLM node.
    pinned: PinSet = Field(default_factory=PinSet)


class JobRequirements(BaseModel):
    title: str
    company: str | None = None
    required_skills: NullableList = Field(default_factory=list)
    preferred_skills: NullableList = Field(default_factory=list)
    responsibilities: NullableList = Field(default_factory=list)
    seniority: str | None = None
    keywords_for_ats: NullableList = Field(default_factory=list)


class TailoredCV(BaseModel):
    headline: str
    summary: str  # 2-4 sentences, job-specific framing
    selected_experiences: list[Experience] = Field(default_factory=list)
    selected_projects: list[Project] = Field(default_factory=list)
    highlighted_skills: list[str] = Field(default_factory=list)
    relevance_notes: dict[str, str] = Field(default_factory=dict)  # internal, not rendered


class ValidationFlag(BaseModel):
    """One tailored claim that could not be traced back to the profile."""

    item: str  # the bullet/skill text that was flagged
    kind: str  # "bullet" | "skill" | "experience" | "project"
    reason: str
    similarity: float | None = None


class ValidationResult(BaseModel):
    passed: bool
    flags: list[ValidationFlag] = Field(default_factory=list)
    needs_review: bool = False


class CoverLetter(BaseModel):
    """Phase 3 output schema; defined now so the API contract is stable."""

    greeting: str
    body_paragraphs: list[str] = Field(default_factory=list)
    closing: str


class ReviewItem(BaseModel):
    """One flagged claim as presented to the human reviewer.

    A `ValidationFlag` enriched for review: it carries a stable `id` the
    reviewer's decision refers to, and the closest profile text the gate could
    find, so the person can judge without re-reading the whole profile.
    """

    id: str  # stable within one tailoring run, e.g. "flag-0"
    item: str  # the flagged bullet/skill/experience/project text
    kind: str  # "bullet" | "skill" | "experience" | "project"
    reason: str
    similarity: float | None = None
    closest_profile_text: str | None = None  # nearest profile claim, if any
    source: str | None = None  # source doc id backing that nearest claim


class ReviewRequest(BaseModel):
    """What the graph hands a human when it pauses before rendering."""

    tailor_id: str
    items: list[ReviewItem] = Field(default_factory=list)
    brief: str = ""  # optional reviewer-facing explanation from the review agent


class ReviewDecision(BaseModel):
    """The human's answer, resumed back into the paused graph.

    `approvals` maps `ReviewItem.id` to whether that claim may stay. Anything
    not approved is **removed** from the tailored CV before rendering — the
    reviewer never has to choose between shipping an unsupported claim and
    throwing the whole run away.
    """

    approvals: dict[str, bool] = Field(default_factory=dict)
    approve_all: bool = False
    notes: str = ""


# --- CV chat (Phase 10) ------------------------------------------------------


class CVEdit(BaseModel):
    """One edit the chat agent wants applied to the draft CV.

    Index conventions (both shown numbered in the prompt):

    - ``pin`` / ``unpin`` / ``include`` address the **profile** list for
      ``target`` by ``index``.
    - ``exclude`` / ``rewrite_bullet`` / ``reorder`` address the **draft CV**
      list for ``target``.
    - ``set_headline`` / ``set_summary`` take ``text``; ``regenerate`` re-runs
      tailoring with ``text`` as extra instructions and every pin as a
      must-include.
    """

    op: Literal[
        "pin",
        "unpin",
        "include",
        "exclude",
        "set_headline",
        "set_summary",
        "rewrite_bullet",
        "reorder",
        "regenerate",
    ]
    target: Literal["experience", "project", "skill"] | None = None
    index: int | None = None
    bullet_index: int | None = None
    text: str | None = None
    order: list[int] = Field(default_factory=list)


class CVEditPlan(BaseModel):
    """Structured output of the chat agent: what to say and what to change."""

    reply: str
    edits: list[CVEdit] = Field(default_factory=list)


class ChatTurn(BaseModel):
    """One message in a CV chat session."""

    role: Literal["user", "assistant"]
    content: str
    at: datetime


class ChatSnapshot(BaseModel):
    """The undoable part of a chat session: draft, pins and their validation."""

    draft: TailoredCV
    pins: PinSet = Field(default_factory=PinSet)
    validation: ValidationResult


class ChatSession(BaseModel):
    """A CV chat bound to one tailoring run, persisted as ``chat.json``.

    `undo` holds earlier snapshots, newest last, capped by the store.
    """

    tailor_id: str
    profile_id: str
    profile_version: int
    current: ChatSnapshot
    history: list[ChatTurn] = Field(default_factory=list)
    undo: list[ChatSnapshot] = Field(default_factory=list)


# --- Profile chat (Phase 11) -------------------------------------------------

ProfileSection = Literal["experience", "project", "skill", "education", "certification"]

PROFILE_SECTIONS: tuple[str, ...] = (
    "experience",
    "project",
    "skill",
    "education",
    "certification",
)


class ProfileSelection(BaseModel):
    """Which profile items are ticked for "Save selection as new profile".

    Stores the **unticked** (excluded) item keys per section, so an item that
    appears later (a new profile version) starts out ticked. Keys are item
    identities, not positions — see :func:`src.agents.profile_chat.item_key`.
    """

    excluded: dict[ProfileSection, list[str]] = Field(default_factory=dict)

    def is_excluded(self, section: str, key: str) -> bool:
        """Whether the item with ``key`` in ``section`` is unticked."""
        return key in self.excluded.get(section, [])


class ProfileEdit(BaseModel):
    """One selection change the profile chat agent wants applied.

    ``indices`` are the bracketed PROFILE positions in the prompt listing for
    ``section``.

    - ``select`` / ``deselect``: tick / untick the listed items.
    - ``select_only``: tick exactly the listed items in ``section``, untick the rest.
    - ``select_all`` / ``deselect_all``: the whole section (``indices`` ignored).
    """

    op: Literal["select", "deselect", "select_only", "select_all", "deselect_all"]
    section: ProfileSection
    indices: list[int] = Field(default_factory=list)


class ProfileEditPlan(BaseModel):
    """Structured output of the profile chat agent."""

    reply: str
    edits: list[ProfileEdit] = Field(default_factory=list)


class ProfileChatSession(BaseModel):
    """A chat bound to one profile, persisted as ``profiles/<id>/chat.json``.

    It always works on the profile's latest version; `profile_version` records
    the version last seen. `undo` holds earlier selections, newest last.
    """

    profile_id: str
    profile_version: int
    selection: ProfileSelection = Field(default_factory=ProfileSelection)
    history: list[ChatTurn] = Field(default_factory=list)
    undo: list[ProfileSelection] = Field(default_factory=list)


# --- Accounts & password auth (Phase 7, design doc §14.4) -------------------
#
# The normalized email is the user-id (R4); the on-disk handle is sha256(email)
# (§14.3), computed in auth_store — never stored in these records as a path.
# The password is stored only as a bcrypt hash (`password_hash`); the raw
# password never touches disk, and neither does a raw session cookie (that hash
# IS the session filename).
#
# Email verification is currently OFF (Phase 7.f): sign-up sets a password and
# opens a session immediately. `email_verified` is retained on the record (and
# stamped True at creation) so the flag can be reactivated later without a
# migration.


class User(BaseModel):
    """A registered account. ``email`` (normalized) is the user-id (R4)."""

    email: EmailStr  # normalized (strip().lower()) — this IS the user-id
    display_email: str  # as typed, for showing back
    first_name: str
    last_name: str
    password_hash: str | None = None  # bcrypt hash; None only for legacy records
    email_verified: bool = True  # verification is off (7.f); kept for later reuse
    created_at: datetime
    verified_at: datetime | None = None
    last_login_at: datetime | None = None
    password_updated_at: datetime | None = None


class Challenge(BaseModel):
    """A proof-of-receipt record, stored at ``auth/challenges/{lookup}.json``.

    ``purpose`` binds the challenge to its flow (a signup proof presented to the
    sign-in path is rejected even while unexpired) and ``method`` to how it is
    presented (a code cannot be replayed through the link path).
    """

    email: str  # the user-id it proves
    purpose: Literal["signup", "signin"]
    method: Literal["code", "link"]
    attempts: int = 0  # code only; link is single-shot by construction
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None


class Session(BaseModel):
    """A server-side session, stored at ``auth/sessions/{sha256(cookie)}.json``."""

    email: str  # the user-id
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime


class SignUpRequest(BaseModel):
    """Sign-up body. ``password`` is validated against the rule server-side."""

    first_name: str
    last_name: str
    email: EmailStr
    password: str


class SignInRequest(BaseModel):
    """Sign-in body: email + password (the password is the credential)."""

    email: EmailStr
    password: str


class ChangePasswordRequest(BaseModel):
    """Change the signed-in account's password: current proof + new password."""

    current_password: str
    new_password: str


class UserPublic(BaseModel):
    """The account fields returned by ``GET /auth/me`` and ``/auth/verify``."""

    email: EmailStr
    first_name: str
    last_name: str
