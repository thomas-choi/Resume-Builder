"""Environment-driven configuration for the resume builder."""

import os
import re
from pathlib import Path

from dotenv import load_dotenv
import sys; 

load_dotenv()

ANTHROPIC_API_KEY: str | None = os.getenv("ANTHROPIC_API_KEY")
# Optional. Raises GitHub rate limits *and* unlocks the richer GraphQL
# contribution data (repositoriesContributedTo + per-repo commit counts).
GITHUB_TOKEN: str | None = os.getenv("GITHUB_TOKEN")

# GitHub ingestion: whether to look beyond owned/org repos for contributions to
# other people's repos (extra search/GraphQL calls — set false to disable), and
# how many such external repos to keep (ranked by contribution volume).
GITHUB_INCLUDE_CONTRIBUTIONS: bool = os.getenv(
    "GITHUB_INCLUDE_CONTRIBUTIONS", "true"
).strip().lower() in ("1", "true", "yes", "on")
GITHUB_MAX_EXTERNAL_REPOS: int = int(os.getenv("GITHUB_MAX_EXTERNAL_REPOS", "15"))

# Private repos (personal and organization) are read only when GITHUB_TOKEN
# belongs to the very username being ingested — never for a third party. Their
# names, descriptions and READMEs then reach the extraction LLM, so set false to
# keep ingestion to public data only.
GITHUB_INCLUDE_PRIVATE: bool = os.getenv(
    "GITHUB_INCLUDE_PRIVATE", "true"
).strip().lower() in ("1", "true", "yes", "on")
# Organization/collaborator repos are kept only when the user actually committed
# to them, which costs one commit probe per candidate repo; these cap the probe
# budget and how many surviving repos are rendered (most recent first).
GITHUB_MAX_CONTRIBUTION_PROBES: int = int(
    os.getenv("GITHUB_MAX_CONTRIBUTION_PROBES", "150")
)
GITHUB_MAX_ORG_REPOS: int = int(os.getenv("GITHUB_MAX_ORG_REPOS", "20"))
# Repository depth analysis (Phase 10): reads each owned/org repo's manifests,
# tree and activity so the source document carries the *stack* a repo uses, its
# size and its complexity — not just its languages.
#   off      — Phase 9 behaviour, no extra calls.
#   standard — one recursive tree call + up to GITHUB_MAX_MANIFESTS_PER_REPO
#              blob fetches per repo (≤5 extra calls/repo).
#   deep     — adds contributors and releases (≤7 extra calls/repo).
# Analysis is skipped entirely without a token: 25 repos at `deep` is ~175 extra
# calls, comfortable against the 5,000/hr authenticated limit and impossible
# against the 60/hr anonymous one.
GITHUB_ANALYZE_DEPTH: str = os.getenv("GITHUB_ANALYZE_DEPTH", "standard").strip().lower()
if GITHUB_ANALYZE_DEPTH not in ("off", "standard", "deep"):
    GITHUB_ANALYZE_DEPTH = "standard"
# Analysis budget: the N most recently active owned/org repos are analysed, the
# rest render as they did before Phase 10.
GITHUB_MAX_ANALYZED_REPOS: int = int(os.getenv("GITHUB_MAX_ANALYZED_REPOS", "25"))
GITHUB_MAX_MANIFESTS_PER_REPO: int = int(
    os.getenv("GITHUB_MAX_MANIFESTS_PER_REPO", "4")
)
# Line counts: `estimate` derives them from the exact /languages byte counts at
# zero extra call cost and renders them hedged; `off` omits the figure.
# (`exact`, a tarball download and real count, is not implemented — see
# PLAN.md §10.b.)
GITHUB_LOC_MODE: str = os.getenv("GITHUB_LOC_MODE", "estimate").strip().lower()
if GITHUB_LOC_MODE not in ("estimate", "off"):
    GITHUB_LOC_MODE = "estimate"

# A GitHub source is one document holding every repo, which at ~50 repos asks
# the extractor for more structured output than it reliably returns (observed:
# a response with no tool call at all, losing the whole source). Repos are
# extracted this many at a time; smaller = more calls, less truncation risk.
# Phase 10 adds ~12-18 lines per repo, so the default drops to 6 whenever
# analysis is on (an explicit env value still wins).
GITHUB_REPOS_PER_EXTRACTION: int = int(
    os.getenv(
        "GITHUB_REPOS_PER_EXTRACTION",
        "10" if GITHUB_ANALYZE_DEPTH == "off" else "6",
    )
)

# LLM provider config (same method as FUND's AgentConfig / get_llm)
LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "anthropic")
LLM_API_KEY: str | None = os.getenv("LLM_API_KEY") or ANTHROPIC_API_KEY
# Optional: current Claude models reject non-default sampling params, so
# temperature is only passed to the provider when explicitly set.
LLM_TEMPERATURE: float | None = (
    float(os.environ["LLM_TEMPERATURE"]) if os.getenv("LLM_TEMPERATURE") else None
)
LLM_MAX_TOKENS: int = int(os.getenv("LLM_MAX_TOKENS", "8000"))
LLM_BASE_URL: str | None = os.getenv("LLM_BASE_URL")
# Max seconds of inactivity tolerated by the provider client
LLM_STREAM_TIMEOUT_S: int = int(os.getenv("LLM_STREAM_TIMEOUT_S", "90"))

EXTRACTION_MODEL: str = os.getenv("EXTRACTION_MODEL", "claude-haiku-4-5-20251001")
SYNTHESIS_MODEL: str = os.getenv("SYNTHESIS_MODEL", "claude-sonnet-5")
TAILORING_MODEL: str = os.getenv("TAILORING_MODEL", "claude-sonnet-5")
VALIDATION_MODEL: str = os.getenv("VALIDATION_MODEL", "claude-sonnet-5")
# The cover letter reuses the tailoring tier unless overridden — it is the same
# "re-frame profile facts for one posting" task, under the same no-fabrication rules.
COVER_LETTER_MODEL: str = os.getenv("COVER_LETTER_MODEL", TAILORING_MODEL)


def _stage_temperature(name: str, default: float | None = None) -> float | None:
    """Per-stage sampling temperature, falling back to the global setting.

    The stages want different things from the same provider: extraction and
    validation are transcription tasks where sampling variance shows up as
    malformed tool calls and dropped sources, while the tailoring and cover
    letter stages are writing tasks that benefit from some. One global
    `LLM_TEMPERATURE` cannot serve both, so each stage takes an override and
    only falls back to the global value when its own is unset.
    """
    raw = os.getenv(name)
    if raw:
        return float(raw)
    return default if default is not None else LLM_TEMPERATURE


EXTRACTION_TEMPERATURE: float | None = _stage_temperature("EXTRACTION_TEMPERATURE")
SYNTHESIS_TEMPERATURE: float | None = _stage_temperature("SYNTHESIS_TEMPERATURE")
TAILORING_TEMPERATURE: float | None = _stage_temperature("TAILORING_TEMPERATURE")
VALIDATION_TEMPERATURE: float | None = _stage_temperature("VALIDATION_TEMPERATURE")
# Same reasoning as COVER_LETTER_MODEL: the cover letter is the tailoring task.
COVER_LETTER_TEMPERATURE: float | None = _stage_temperature(
    "COVER_LETTER_TEMPERATURE", TAILORING_TEMPERATURE
)

# Structured extraction is sampled output: a provider intermittently returns a
# tool call whose arguments are not valid JSON, or whose nested lists come back
# JSON-encoded as strings. Salvage repairs what it can (see
# `src.agents.extraction`); this is how many times the call itself is re-issued
# before the source (or, for GitHub, the repo) is reported as skipped.
EXTRACTION_MAX_ATTEMPTS: int = max(1, int(os.getenv("EXTRACTION_MAX_ATTEMPTS", "3")))

DATA_DIR: Path = Path(os.getenv("DATA_DIR", "./data"))

# Document rendering (Phase 3). The renderer is pure Python (python-docx); PDF
# is produced by converting the rendered .docx with headless LibreOffice, which
# is installed in the Docker image but optional locally — a missing binary
# degrades to "docx only" with a WARNING, never a failed tailoring run.
DOCX_TEMPLATE: Path | None = (
    Path(os.environ["DOCX_TEMPLATE"]) if os.getenv("DOCX_TEMPLATE") else None
)
RENDER_PDF: bool = os.getenv("RENDER_PDF", "true").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
LIBREOFFICE_BIN: str = os.getenv("LIBREOFFICE_BIN", "soffice")
LIBREOFFICE_TIMEOUT_S: int = int(os.getenv("LIBREOFFICE_TIMEOUT_S", "120"))

# Human review (Phase 4). The review agent only *explains* the validation flags
# to the person deciding on them, so it reuses the validation tier; set
# REVIEW_AGENT_ENABLED=false to pause for review without spending an LLM call
# (the flags themselves, not the brief, are what gate rendering).
REVIEW_MODEL: str = os.getenv("REVIEW_MODEL", VALIDATION_MODEL)
REVIEW_TEMPERATURE: float | None = _stage_temperature(
    "REVIEW_TEMPERATURE", VALIDATION_TEMPERATURE
)
REVIEW_AGENT_ENABLED: bool = os.getenv(
    "REVIEW_AGENT_ENABLED", "true"
).strip().lower() in ("1", "true", "yes", "on")
# Bound on the review agent's tool-calling loop (it loads skill bodies on
# demand); exceeding it yields no brief rather than looping.
REVIEW_MAX_TOOL_ITERATIONS: int = int(os.getenv("REVIEW_MAX_TOOL_ITERATIONS", "4"))

# Built frontend (Phase 4). When this directory holds an index.html the API
# serves the review UI at `/`; otherwise `/` redirects to the API docs, so a
# backend-only checkout (or `uvicorn` before `npm run build`) still works.
FRONTEND_DIR: Path = Path(os.getenv("FRONTEND_DIR", "./frontend/dist"))

# Directory holding the versioned agent skills (SKILL.md per agent). Skills are
# prompt *content* (reasoning strategies/heuristics), not secrets, and ship in
# the image. A missing dir degrades gracefully to inline-prompt behavior.
SKILLS_DIR: Path = Path(os.getenv("SKILLS_DIR", "./skills"))

# Accounts / passwordless auth (Phase 7). 7.a adds only the mail rows; the
# auth-flow rows (verify method, TTLs, session cookie, rate limit) arrive with
# 7.b. `AUTH_ENABLED` / `SINGLE_USER_EMAIL` land in 7.c (below) — they only
# matter once the stores take a per-user root.


def _flag(name: str, default: str = "true") -> bool:
    """Parse a boolean env var the same way as RENDER_PDF."""
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _local_loopback_aliases() -> frozenset[str]:
    """Common loopback origins accepted when the app is configured for local dev.

    Browsers may reach the same service through either `localhost` or
    `127.0.0.1`, so when the app is running on loopback we accept both by
    default unless the allow-list is explicitly overridden.
    """
    # print(f"*** ==>   _local_loopback_aliases: PUBLIC_HOST={PUBLIC_HOST} API_PORT={API_PORT}")
    # sys.stdout.flush()

    if PUBLIC_HOST not in ("localhost", "127.0.0.1", "0.0.0.0"):
        return frozenset(
            f"{PUBLIC_SCHEME}://{host}:{API_PORT}" for host in ("localhost", "127.0.0.1")
        )
    return frozenset()


def _origins(name: str, default: str) -> frozenset[str]:
    """Parse a comma-separated origin allow-list, trimming a trailing slash.

    Each entry is a full browser origin (scheme + host + optional port), e.g.
    ``http://localhost:8000,http://127.0.0.1:8000``. Empty entries are dropped.
    """
    raw = os.getenv(name, default)
    values = frozenset(o.strip().rstrip("/") for o in raw.split(",") if o.strip())

    # print(f"*** ==>   _origins: {name} = {values} (raw={raw!r})")
    # sys.stdout.flush()

    if "localhost" not in raw:
        values |= _local_loopback_aliases()
    # print(f"*** ==>   _origins: {name} = {values} (after local aliases)")
    # sys.stdout.flush()

    return values


# Mail delivery (§14.9). `file` (default) drops a complete .eml into the outbox
# so the whole sign-up/sign-in flow is exercisable with no SMTP server;
# `console` logs the code/link; `smtp` sends for real via stdlib smtplib.
EMAIL_BACKEND: str = os.getenv("EMAIL_BACKEND", "file")
EMAIL_FROM: str = os.getenv("EMAIL_FROM", "no-reply@localhost")
EMAIL_OUTBOX_DIR: Path = Path(os.getenv("EMAIL_OUTBOX_DIR", "./data/auth/outbox"))
SMTP_HOST: str | None = os.getenv("SMTP_HOST")
SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER: str | None = os.getenv("SMTP_USER")
SMTP_PASSWORD: str | None = os.getenv("SMTP_PASSWORD")
SMTP_STARTTLS: bool = _flag("SMTP_STARTTLS", "true")
SMTP_TIMEOUT_S: int = int(os.getenv("SMTP_TIMEOUT_S", "10"))

# Auth flow (§14.10). Added in 7.b; NOT AUTH_ENABLED/SINGLE_USER_EMAIL (7.c).
AUTH_VERIFY_METHOD: str = os.getenv("AUTH_VERIFY_METHOD", "code")  # code | link
VERIFY_CODE_LENGTH: int = int(os.getenv("VERIFY_CODE_LENGTH", "6"))
AUTH_MAX_CODE_ATTEMPTS: int = int(os.getenv("AUTH_MAX_CODE_ATTEMPTS", "5"))

# --- Public address (single source of truth) --------------------------------
# One scheme+host+port describes how the app is reached, so moving a deployment
# (a LAN box, a cloud host on an assigned port) changes only these three, and
# both the magic-link base URL and the CSRF origin allow-list derive from them.
# API_PORT is the same knob the container binds (API_PORT > $PORT > 8000), read
# here only to build the URL/origins. Either derived value can still be pinned
# explicitly via its own env var — e.g. a dev setup whose UI loads from a
# separate Vite port lists both origins in AUTH_ALLOWED_ORIGINS by hand.
API_PORT: int = int(os.getenv("API_PORT") or os.getenv("PORT") or "8000")
PUBLIC_HOST: str = os.getenv("PUBLIC_HOST", "localhost")
PUBLIC_SCHEME: str = os.getenv("PUBLIC_SCHEME", "http")  # set https behind TLS
_DERIVED_BASE_URL = f"{PUBLIC_SCHEME}://{PUBLIC_HOST}:{API_PORT}"
# Base for magic links + the "you already have an account" mail. Never derived
# from the request Host header (a forged Host would point the link elsewhere).
PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", _DERIVED_BASE_URL)
# Origins the browser may POST /auth/* from (§14.9 CSRF gate). A present
# `Origin` header must be in this set. Comma-separated; defaults to just
# PUBLIC_BASE_URL (the single derived origin). Set it explicitly only when the
# UI loads from more than one origin, e.g. a separate dev-server port.
AUTH_ALLOWED_ORIGINS: frozenset[str] = _origins(
    "AUTH_ALLOWED_ORIGINS", PUBLIC_BASE_URL
)
SESSION_COOKIE_NAME: str = os.getenv("SESSION_COOKIE_NAME", "rb_session")
SESSION_COOKIE_SECURE: bool = _flag("SESSION_COOKIE_SECURE", "true")
SESSION_TTL_S: int = int(os.getenv("SESSION_TTL_S", "1209600"))  # 14 days, sliding
SIGNUP_TTL_S: int = int(os.getenv("SIGNUP_TTL_S", "1800"))  # 30 min
SIGNIN_TTL_S: int = int(os.getenv("SIGNIN_TTL_S", "900"))  # 15 min
AUTH_MAX_SENDS_PER_HOUR: int = int(os.getenv("AUTH_MAX_SENDS_PER_HOUR", "5"))

# Per-user isolation (§14.10, added in 7.c). `AUTH_ENABLED=false` runs the
# legacy single-user mode: `current_user` returns a synthetic verified account
# for `SINGLE_USER_EMAIL` instead of reading a cookie, and every run's data is
# rooted under that one account — the same code path as a real signed-in user,
# so auth-off never becomes the untested branch (§14.11).
AUTH_ENABLED: bool = _flag("AUTH_ENABLED", "true")
# `local@example.com`, not the design's literal `local@localhost`: the account
# is a real `User` (its record round-trips through `create_user` in migration),
# whose `email` field is an `EmailStr` — and `localhost` has no dot, so it fails
# that validation. `example.com` is the IANA-reserved placeholder domain, so no
# mail is ever deliverable to it, which is exactly right for an offline account.
SINGLE_USER_EMAIL: str = os.getenv("SINGLE_USER_EMAIL", "local@example.com")

# The path-safe handle allowlist — see :func:`src.utils.auth_store.uid`, which
# only ever emits these characters. Asserted in user_root as belt-and-braces, so
# a handle carrying a separator can never name a directory.
_UID_RE = re.compile(r"^[a-z0-9._+=-]+$")


def user_root(email: str) -> Path:
    """The per-account storage root ``DATA_DIR/users/{uid}`` (§14.8).

    The single place ``DATA_DIR/"users"/uid`` is spelled. ``uid`` (the normalized
    email made path-safe) is computed by :mod:`src.utils.auth_store` (never
    re-implemented here) so the on-disk handle and the auth store's account
    filenames stay in lock-step. The email is the user-id, so it appears legibly
    in the path (§14.3).

    Raises:
        ValueError: If the computed ``uid`` contains anything outside the
            path-safe allowlist — impossible for a real handle, asserted anyway
            as defense in depth against a separator ever reaching a directory name.
    """
    from src.utils import auth_store  # local import: auth_store imports config

    handle = auth_store.uid(email)
    if not _UID_RE.fullmatch(handle):
        raise ValueError(f"invalid user handle {handle!r}")
    return DATA_DIR / "users" / handle


def within(root: Path, path: Path) -> bool:
    """Whether ``path`` resolves to somewhere inside ``root`` (§14.2, §14.8).

    Each store asserts this before opening anything — defense in depth against a
    malformed id inside one user's own tree escaping via ``..`` or an absolute
    path, even after the separator-free id checks.
    """
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


# Logging: level name (DEBUG/INFO/WARNING/ERROR); unset LOG_FILE = console only
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
LOG_FILE: Path | None = Path(os.environ["LOG_FILE"]) if os.getenv("LOG_FILE") else None

# difflib similarity below which a tailored bullet triggers the LLM cross-check
VALIDATION_SIMILARITY_THRESHOLD: float = float(
    os.getenv("VALIDATION_SIMILARITY_THRESHOLD", "0.55")
)
