# Implementation Plan — Career Profile & Targeted CV Generator (all phases)

## Context

The repo is a fresh scaffold containing only `TECHNICAL-DESIGN.md`, which specifies a two-stage LangGraph agent pipeline: (1) ingest career sources (CV docx/PDF, GitHub, LinkedIn export, free text) into a canonical `CareerProfile`; (2) given a job post, generate a tailored CV (optionally a cover letter) with an anti-fabrication validation gate, rendered to docx/PDF, reviewed by a human before final output. No source code exists yet.

Decisions agreed with the user:
- **FastAPI from day one**, all agents in **one Docker container**.
- **Storage: versioned JSON files** (single-user), no Postgres.
- Phasing follows the design doc's build order (§12): core pipeline first, then LinkedIn, rendering, and UI as subsequent phases — **this plan covers all phases through the complete design doc**.

Branch per phase: `feat/core-pipeline`, `feat/linkedin-ingest`, `feat/document-render`, `feat/review-ui` (never commit to main).

## Architecture decisions (apply to all phases)

- **Two LangGraph `StateGraph`s** sharing one schema module, since the stages run at different times:
  - **Ingestion graph:** `ingest_sources → extract_source (per source) → synthesize_profile → store_profile`
  - **Tailoring graph:** `analyze_job → tailor_cv → validate_cv` (Phase 3 adds `render_document`; Phase 4 adds a human-review `interrupt()` before it)
  - State is a `TypedDict` at the top of each graph file; node names are verbs.
- **Deterministic parsing before LLM**: docx/PDF/GitHub/LinkedIn ingestion nodes are pure Python. LLM calls happen only in extraction, synthesis, job-analysis, tailoring, validation.
- **Model tiering** (env-configurable defaults): Haiku (`claude-haiku-4-5-20251001`) for per-source extraction; Sonnet (`claude-sonnet-5`) for synthesis, job analysis, tailoring; validation defaults to Sonnet with env override to Opus (`claude-opus-4-8`).
- **Structured output**: every LLM node uses `ChatAnthropic(...).with_structured_output(<PydanticModel>)` — no free-form JSON parsing.
- **Traceability**: every `Experience`/`Project`/`Skill` carries `source`; synthesis populates `raw_source_map` (claim → source doc id). Cross-source conflicts go into a `CareerProfile.conflicts` list — surfaced, never silently resolved.
- **Validation gate**: (a) non-LLM check — every `TailoredCV` bullet/skill must map to a profile entry via `raw_source_map`, with difflib similarity vs. the original bullet; (b) LLM cross-check on anything below threshold. Flags returned as `needs_review`. In Phases 1–3 human review is client-side; Phase 4 upgrades it to a LangGraph `interrupt()` with checkpointer, per design doc §8.

## File layout (end state)

```
requirements.txt, .env.example, Dockerfile, docker-compose.yml, PLAN.md
src/
├── config.py                  # env loading (python-dotenv), model names, data dir
├── models/schemas.py          # SourceDocument, Experience, Project, Skill, CareerProfile,
│                              # JobRequirements, TailoredCV, ValidationResult, CoverLetter
├── tools/
│   ├── docx_reader.py         # python-docx, headers as section boundaries
│   ├── pdf_reader.py          # pdfplumber; per-page extraction; two-column caveat documented
│   ├── github_client.py       # httpx vs api.github.com: repos, languages, README excerpts (truncated)
│   ├── linkedin_export.py     # Phase 2: parse official data-export ZIP (Positions/Education/Skills/Certifications CSVs)
│   └── docx_renderer.py       # Phase 3: python-docx template rendering (+ PDF via LibreOffice headless)
├── agents/
│   ├── ingestion_graph.py     # IngestionState TypedDict + StateGraph wiring
│   ├── tailoring_graph.py     # TailoringState TypedDict + StateGraph wiring (+checkpointer in Phase 4)
│   ├── extraction.py          # extract_source node (Haiku)
│   ├── synthesis.py           # synthesize_profile node (Sonnet): dedupe, conflict surfacing, narrative
│   ├── job_analysis.py        # analyze_job node → JobRequirements
│   ├── tailoring.py           # tailor_cv node → TailoredCV (hard no-fabrication rules in system prompt)
│   ├── validation.py          # validate_cv node: source-map check + similarity + LLM cross-check
│   └── document.py            # Phase 3: render_document node (no LLM)
├── chains/prompts/            # one prompt-template module per LLM agent
├── utils/
│   ├── profile_store.py       # versioned JSON store: data/profiles/{profile_id}/v{n}.json + latest pointer
│   ├── run_store.py           # per-run provenance: data/sources/{run_id}/ + data/output/{run_id}/output.json + manifest
│   └── logging_setup.py       # root logging config + run_id log correlation (contextvar)
└── api/
    ├── main.py                # FastAPI app factory; serves built frontend in Phase 4
    └── routes.py
frontend/                      # Phase 4: React + Vite + TanStack
tests/
├── conftest.py                # fixtures: sample docx/pdf/LinkedIn-export files, mocked LLMs, tmp data dir
├── unit/                      # no real API calls; LLMs mocked
└── integration/               # @pytest.mark.integration; real Anthropic/GitHub APIs
data/
├── profiles/                  # gitignored runtime storage (versioned profiles)
├── sources/{run_id}/          # archived raw inputs per ingest run (cv/, github.json, linkedin-summary.txt, manifest.json)
└── output/{run_id}/output.json  # copy of the synthesized profile per run
```

## Environment variables (`.env.example`, kept in sync every phase)

```
ANTHROPIC_API_KEY=sk-...
GITHUB_TOKEN=ghp-...            # optional, raises GitHub rate limits
EXTRACTION_MODEL=claude-haiku-4-5-20251001
SYNTHESIS_MODEL=claude-sonnet-5
TAILORING_MODEL=claude-sonnet-5
VALIDATION_MODEL=claude-sonnet-5
DATA_DIR=./data
```

---

## Phase 1 — Core pipeline + FastAPI + Docker (design doc §12 steps 1–4)

1. **Scaffold** — branch `feat/core-pipeline`; `.venv`; `requirements.txt` (langgraph, langchain-anthropic, fastapi, uvicorn, python-docx, pdfplumber, httpx, python-dotenv, pydantic, sse-starlette, pytest, pytest-mock, pytest-asyncio); `.env.example`; verify `.gitignore` covers `.env`, `.venv/`, `data/`.
2. **Schemas** — `src/models/schemas.py` exactly per design doc §4/§6/§7, plus `ValidationResult` and `CareerProfile.conflicts`.
3. **Ingestion tools** — docx/pdf readers, GitHub client, free-text passthrough → `SourceDocument` objects.
4. **Extraction + synthesis agents**, ingestion graph wiring, `profile_store`.
5. **Job analysis, tailoring, validation agents**, tailoring graph wiring.
6. **FastAPI layer + Docker** — endpoints below; SSE via in-process job registry + `asyncio.Queue`; `Dockerfile` (python:3.11-slim, uvicorn on `0.0.0.0`) + `docker-compose.yml` (one service, `.env`, `data/` volume).

| Endpoint | Behavior |
|---|---|
| `POST /ingest` | multipart: CV file(s) + optional `github_username` + optional `free_text` → runs ingestion graph → `run_id` + `profile_id` + `CareerProfile` (incl. `conflicts`); archives raw inputs + output copy per `run_id` |
| `GET /ingest/{job_id}/events` | SSE per-node progress |
| `GET /profile/{profile_id}` | latest version; `?version=n` for specific |
| `PUT /profile/{profile_id}` | save user-edited profile as new version (v1 conflict resolution) |
| `POST /tailor` | `profile_id` + job post text → `TailoredCV` + `ValidationResult` |
| `GET /healthz` | liveness |

**Tests:** `tests/unit/` — schemas, docx/pdf readers (fixture files), github client (mocked httpx), extraction/synthesis (mocked LLM; dedupe + conflict logic), tailoring (subset-of-profile invariant), **validation (key suite: fabricated bullet → flagged; reworded-but-sourced → passes; unsourced skill → flagged)**, profile_store versioning, API via `TestClient` with graphs mocked. `tests/integration/test_pipeline.py` — real end-to-end on a sample CV.

#### Phase 1.a — Run tracking & provenance (`run_id`)

An enhancement to Phase 1 that gives end-to-end traceability between pipeline steps. Previously
`/ingest` kept no record of its inputs — uploaded CVs were parsed from a temp file then deleted,
GitHub/free-text were discarded, and only the final profile was stored; neither `job_id` (SSE
progress) nor `profile_id` (storage key) tied raw inputs to the produced output.

- **`run_id`** — one correlation id per `/ingest` execution. Reuses the `job_id` (they are 1:1);
  generated when the client doesn't pass one. Distinct from `profile_id` (which evolves across runs).
- **`src/utils/run_store.py`** (mirrors `profile_store.py`) archives, keyed by `run_id`:
  - `data/sources/{run_id}/cv/<original-name>` — raw uploaded CV bytes, persisted **before** parsing
    (so inputs survive even if the graph later fails). Filenames are sanitized (`Path(name).name`).
  - `data/sources/{run_id}/github/github.json` — the serialized GitHub `SourceDocument`.
  - `data/sources/{run_id}/linkedin/linkedin-summary.txt` — the free-text input. **LinkedIn is mapped
    through the existing `free_text` path** and archived here; no dedicated LinkedIn ingestion is built
    (that remains Phase 2 below).
  - `data/sources/{run_id}/manifest.json` — index of the above (category, filename, size, sha256),
    linked to the produced `profile_id`/`version`.
  - `data/output/{run_id}/output.json` — a copy of the synthesized profile, written by `store_profile`.
- **Log correlation** — a `contextvars` `run_id` field (`logging_setup.py`) tags every node's log line
  with `[run:<run_id>]`, so a run is greppable across steps.
- **Schema** — `SourceDocument.stored_path` (optional) links a source back to its archived raw file.
- **Retention note** — raw CVs are now **retained** where they were previously deleted; documented in
  `OPERATIONS.md`. `data/` remains gitignored.

**Tests:** `tests/unit/test_run_store.py` (save/sanitize/manifest/output roundtrip); extended
`test_api.py` (asserts `sources/{run_id}/` files, `manifest.json`, and `run_id` in the response);
extended `test_graphs.py` (`store_profile` writes `output/{run_id}/output.json`); extended
`test_logging_setup.py` (`[run:...]` tag).

#### Phase 1.b — Enhance agents to use `SKILL.md` (FUND skills mechanism)

An enhancement to Phase 1 that moves each agent's hand-tuned reasoning guidance
(tailoring heuristics, anti-fabrication rules, synthesis dedupe/conflict strategy)
out of hardcoded prompt strings and into versioned, discoverable **skills** —
reusing FUND's skill machinery verbatim, the same way `src/agents/llm.py` and
`src/config.py` already mirror `AgentConfig`/`get_llm`. Skills hold *reasoning*
(strategies, heuristics, guidelines) — never actions — matching the contract in
`fund_models/skills.py`'s `load_skill_from_fs` docstring.

- **Reuse `fund_models/skills.py` unchanged** — vendor it (already present, untracked)
  as a package: add `fund_models/__init__.py`, make it importable (installed/`PYTHONPATH`),
  and pin `pyyaml` in `requirements.txt` (imported by `skills.py`). No edits to the file —
  Phase 1.b consumes only `scan_skills()`. `fund_models/agent_base.py` is **out of scope
  here**: this repo's agents are LangGraph node functions calling module-level `make_llm`
  (`src/agents/llm.py` already mirrors `AgentBase.get_llm`), not `AgentBase` subclasses, so
  nothing in Phase 1 instantiates `AgentBase`. Adopting the `AgentBase` class (and with it
  `_load_skills`/`get_skills_context`/`register_tool` + the runtime `make_load_skill_tool`
  tool) is deferred to Phase 4, where a tool-calling/DeepAgent node can actually use it.
- **`skills/` directory** at repo root — the migration **authors a basic starter
  `SKILL.md` for every one of the five Phase 1 agents**, so no agent is left without one.
  Each is a real-but-minimal skill: YAML frontmatter (`name`, `description`) + a Markdown
  body seeded from that agent's existing `*_prompt.py` `SYSTEM` text (so day-one behavior
  is unchanged and the bodies can be expanded later), in exactly the shape `scan_skills()`
  parses. One skill per agent:
  - `skills/source-extraction/SKILL.md` (extraction) — what counts as a fact vs. inference;
    keep `source` traceable; how to handle sparse/noisy source text.
  - `skills/profile-synthesis/SKILL.md` (synthesis) — dedupe rules, cross-source conflict
    surfacing (never silently resolve), `raw_source_map` discipline.
  - `skills/job-analysis/SKILL.md` (job_analysis) — how to decompose a posting into
    must-haves vs. nice-to-haves and normalize terminology.
  - `skills/cv-tailoring/SKILL.md` (tailoring) — the current `tailoring_prompt.SYSTEM`
    HARD RULES, lifted verbatim into a skill so they are versioned and testable.
  - `skills/anti-fabrication/SKILL.md` (validation) — the validation cross-check reasoning
    (source-map + similarity thresholds); also composed into the tailoring node's prompt.

  Net mapping is 1:1 agent→primary skill (tailoring additionally composes
  `anti-fabrication`), so all five agents have a starter skill to begin from.
- **`src/agents/skills.py`** — thin project adapter over `fund_models.skills`:
  `resolve_skill(name) -> str` returns a SKILL.md body (frontmatter stripped) for a
  given node, cached; `skills_catalog() -> str` returns the frontmatter-only summary
  (`AgentBase.get_skills_context` format) for discovery. `SKILLS_DIR` resolves from
  config (default `./skills`), so a missing dir degrades gracefully to today's
  behavior (empty context → prompts unchanged).
- **Wire into the structured-output nodes** — these are single-shot
  `with_structured_output` calls, not tool-calling loops, so skills are resolved
  **deterministically by node** rather than via the `load_skill` tool: each prompt
  module gains a `{skill}` slot and the node prepends `resolve_skill("<node-skill>")`
  to its system prompt. `tailoring_prompt.SYSTEM` becomes a thin wrapper that embeds
  the `cv-tailoring` + `anti-fabrication` skills, keeping the prior text as the skill
  body so behavior is unchanged when the skill is present.
- **Migrate the already-implemented Phase 1 agents** — this is a **retrofit of existing
  code**, not new agents. Every Phase 1 node currently carries its reasoning inline in a
  `src/chains/prompts/*_prompt.py` module; each is migrated to source that reasoning from
  its SKILL.md, one node per skill:
  - `src/agents/extraction.py` + `extraction_prompt.py` → `source-extraction`
  - `src/agents/synthesis.py` + `synthesis_prompt.py` → `profile-synthesis`
  - `src/agents/job_analysis.py` + `job_analysis_prompt.py` → `job-analysis`
  - `src/agents/tailoring.py` + `tailoring_prompt.py` → `cv-tailoring` (+ `anti-fabrication`)
  - `src/agents/validation.py` + `validation_prompt.py` → `anti-fabrication`

  Migration is behavior-preserving: the reasoning text moves verbatim from each
  `*_prompt.py` `SYSTEM` string into its SKILL.md body, and the prompt module keeps only
  the structural scaffolding (`{skill}` slot + the `USER` template). Because
  `resolve_skill()` degrades gracefully, a node whose skill is missing falls back to
  today's behavior — so the migration can land node-by-node without breaking the suite.
- **Config/env** — add `SKILLS_DIR=./skills` to `src/config.py` and `.env.example`;
  document that skills are prompt content, not secrets, and ship in the image.

**Tests:** `tests/unit/test_skills.py` — `scan_skills()` finds all shipped SKILL.md
and returns name/description/path; `resolve_skill()` strips frontmatter and raises on
unknown name; `skills_catalog()` lists every skill. Extended tests for every migrated
node — `test_extraction.py`, `test_synthesis.py`, `test_job_analysis.py`,
`test_tailoring.py`, `test_validation.py` — assert the resolved skill body appears in the
system prompt passed to the mocked LLM, and that a missing `SKILLS_DIR` leaves the call
working (graceful degradation, proving behavior-preservation). No new LLM behavior to
integration-test — the
subset/no-fabrication invariants in the Phase 1 suites still gate correctness.

**Verification:** `pytest tests/unit/test_skills.py -v` green; run `python -m
fund_models.skills skills/` and confirm all five skills print with descriptions;
`POST /tailor` with skills present produces the same no-fabrication behavior as before,
and temporarily unsetting `SKILLS_DIR` still succeeds.

#### Phase 1.c — Caller-directed `profile_id` on `POST /ingest`

An enhancement to Phase 1 that lets a caller choose which profile an ingest
writes to, instead of always minting a fresh `profile_id`. Previously `/ingest`
passed only `{run_id, sources}` into the ingestion graph, so `store_profile`
always called `save_profile(profile, None)` → a new random `profile_id` every
run; re-ingesting updated sources into an existing profile was impossible via the
API even though the storage layer already supported it.

- **New optional `profile_id` form field** on `POST /ingest` (`Form(default=None)`).
  Reuses existing plumbing — `IngestionState.profile_id` and
  `profile_store.save_profile(profile, profile_id)` versioning already existed;
  the route just never populated the field.
- **Validation** — `profile_id` becomes a directory name under
  `data/profiles/`, so `_validate_profile_id()` restricts it to
  `[A-Za-z0-9_-]{1,64}` (no path separators/traversal) and returns **400** on bad
  input, validated **before** any raw inputs are archived.
- **Threaded only when provided** — the id is added to the graph `stream_input`
  solely when supplied, so the omit-it default (mint a fresh id) is unchanged.
- **Behavior** — existing id → a **new version** is appended (`v{n+1}`); unknown
  id → created at **v1**; omitted → server mints a fresh id. `profile_id` remains
  **distinct from `run_id`** (an evolving profile vs. one ingest execution); the
  two are cross-referenced via `run_store` manifest/output linkage, not equal.
- **Docs** — `API-REFERENCE.md` (new request field + 400 case),
  `PRODUCT-GUIDE.md` (re-ingest-into-existing-profile flow).

**Tests:** extended `tests/unit/test_api.py` — `FakeIngestionGraph` records its
input state; `test_ingest_threads_caller_profile_id_into_graph` (id reaches
`stream_input`, response echoes it + version), `test_ingest_without_profile_id_lets_store_mint_one`
(key absent when omitted → default mint), `test_ingest_rejects_unsafe_profile_id`
(`../../etc/passwd` → 400).

**Verification:** `pytest tests/unit/test_api.py -v` green; `POST /ingest` with a
`profile_id` for an existing profile returns that id with an incremented
`version` and writes `data/profiles/{profile_id}/v{n+1}.json`; omitting it still
mints a fresh id; an invalid id returns 400.

#### Phase 1.d — Merge previous ingests into a new profile version (`POST /merge`)

An enhancement to Phase 1. Every `/ingest` run is last-write-wins: re-ingesting
to the same `profile_id` (Phase 1.c) produces a version built **only** from that
run's sources, because `synthesize_profile` sees only the current run's
extractions and never the prior stored profile. This phase adds an explicit
**merge** that combines the stored outputs of two or more prior runs into one new
profile version, preserving cross-source dedupe and conflict surfacing. Merge
operates over the **synthesized snapshots** each run already wrote
(`data/output/{run_id}/output.json`) — no CV re-parse and no per-source Haiku
re-extraction.

- **New `POST /merge` endpoint** — JSON body: `run_ids: list[str]` (≥ 2) +
  optional `profile_id` (target). `profile_id` is validated with the Phase 1.c
  `_validate_profile_id` (existing id → new version, omitted → fresh id). Returns
  the new merge `run_id`, `profile_id`, `version`, and the merged `CareerProfile`
  (incl. `conflicts`). Unknown / snapshot-less `run_id` → 404; fewer than 2
  ids → 400; invalid `profile_id` → 400.
- **Load stored snapshots** — a new `run_store.load_output(run_id) ->
  CareerProfile` reads each run's `data/output/{run_id}/output.json` (mirrors the
  existing `save_output`). The route collects the list of prior profiles to merge.
- **Reuse synthesis for the actual merge** — a `merge_profiles(profiles: list[
  CareerProfile]) -> CareerProfile` node (in `src/agents/synthesis.py` or a new
  `src/agents/merge.py`) reuses `SYNTHESIS_MODEL` + the `profile-synthesis` skill
  (one Sonnet call, structured output `CareerProfile`) to dedupe entries
  describing the same job/project across the input profiles and **surface**
  (never silently resolve) cross-profile disagreements, unioning each input
  profile's existing `conflicts`. `raw_source_map` is rebuilt deterministically
  via the existing `synthesis.build_raw_source_map`, and every entry keeps its
  original `source`, so claim→source traceability survives the merge. *(A purely
  deterministic list-union is rejected: it would duplicate the same job across
  sources and drop conflict surfacing — the core anti-fabrication guarantee. A
  merge USER-prompt variant, e.g. `synthesis_prompt.MERGE_USER`, frames the input
  as "already-synthesized profiles to merge" rather than per-source extractions.)*
- **New merge run for provenance** — the merge is itself assigned a fresh
  `run_id`; the merged profile is written to `data/output/{run_new}/output.json`
  (via existing `run_store.save_output`) and its `manifest.json` records
  `merged_from: [run_ids]` (new optional field on `run_store.write_manifest`) and
  links to the produced `profile_id`/`version` via existing `link_profile`. No
  raw source files are archived under `sources/{run_new}/` — a merge run's inputs
  are other runs, referenced by id.
- **Storage** — the merged profile is stored as a new version of the target
  `profile_id` via `profile_store.save_profile` (reusing Phase 1.c semantics).
- **Config/env** — none.

**Tests:** `tests/unit/test_merge.py` — `merge_profiles` with a mocked LLM dedupes
overlapping experiences and surfaces a cross-profile date conflict; `raw_source_map`
is rebuilt and entry `source` fields are preserved; unioned input `conflicts`
carried forward. Extended `test_api.py` — `POST /merge` over two seeded run
outputs returns a new version and the merged profile; unknown `run_id` → 404;
`< 2` ids → 400; invalid `profile_id` → 400 (Phase 1.c path). Extended
`test_run_store.py` — `load_output` roundtrip and `merged_from` in the merge
manifest. No new LLM behavior to integration-test beyond the existing
synthesis/no-fabrication invariants.

**Verification:** seed two runs (`POST /ingest` a CV → r1; `POST /ingest` a GitHub
username → r2), then `POST /merge {run_ids:[r1,r2], profile_id: alice}` →
`GET /profile/alice` latest is the union of both with any conflicting dates in
`conflicts`; `data/output/{run_new}/output.json` exists and its `manifest.json`
carries `merged_from: [r1, r2]` linked to `alice`/`v{n}`.

#### Phase 1.e — Null-tolerant extraction schema + item-level salvage — **implemented 2026-07-21**

A bug fix to Phase 1. A real `POST /ingest` (two CVs + `github_username=thomas-choi`)
failed outright with **HTTP 500** and:

```
{"detail":"ingestion failed: 3 validation errors for SourceExtraction
projects.11.description
  Input should be a valid string [type=string_type, input_value=None, input_type=NoneType]
projects.13.description  ... (same)
projects.27.description  ... (same)"}
```

**Root cause — the skill and the schema contradict each other.**
`skills/source-extraction/SKILL.md` line 12 instructs the model: *"If a field is absent
from the document, leave it empty/null"*, and the "Sparse or noisy sources" section
repeats it. But `Project.description` in `src/models/schemas.py` is a required,
non-nullable `str`. GitHub repos with no repo description contribute no `Description:`
line to the source text (`src/tools/github_client.py:59-60`), so the extractor correctly
emitted `"description": null` for those repos — and Pydantic rejected the **entire**
`SourceExtraction`. Indices 11/13/27 are repo positions within the single
`github:thomas-choi` source document (`MAX_REPOS = 30`). The failure was fatal: three
missing repo descriptions discarded a 30-repo GitHub extraction **and** both parsed CVs,
because `extract_source` (`src/agents/ingestion_graph.py:33-36`) has no error handling.
The same latent trap exists on every other required `str` in the extraction-facing
models. The uploaded CVs *were* archived under `data/sources/{run_id}/` before the
failure (Phase 1.a), so only the LLM work was lost.

**Granularity note (drives the design below):** one `github_username` produces exactly
**one** `SourceDocument` containing all repos (`src/api/routes.py:122-123`), and
`extract_source` iterates over *source documents*. A skip at that level would therefore
throw away all 30 repos to survive 3 bad ones. Per-repo (per-item) resilience must live
**inside `extract_one`**, at the point where the LLM payload is validated — which is the
only place individual projects exist. The source-level guard is kept only as a coarse
last-resort net for hard failures.

- **Fix 1 — schema tolerates `null` (removes the root cause).** In
  `src/models/schemas.py`, add a module-level `mode="before"` validator helper
  (`_blank_if_none` → `"" if v is None else v`, and `_empty_if_none` → `[] if v is None
  else v`) and apply it to the fields the extractor can legitimately null out:
  - `Project.description` (also gains a `= ""` default), `Project.name`, `Project.source`
  - `Experience.company`, `Experience.title`, `Experience.source`
  - `Skill.name`, `Skill.category`
  - list fields via `_empty_if_none`: `Experience.bullets`, `Project.technologies`,
    and the `JobRequirements` list fields (same failure mode on a sparse posting).

  Models that are **not** LLM-extraction targets (`TailoredCV`, `ValidationFlag`,
  `ValidationResult`, `CoverLetter`) stay strict — a `null` there is a real bug and must
  still raise. `SKILL.md` is **not** changed: "never invent, leave it empty/null" is the
  anti-fabrication guarantee, and the schema is what should yield.
- **Fix 1b — `raw_source_map` collision ripple.** `synthesis.build_raw_source_map`
  (`src/agents/synthesis.py:20-31`) keys projects by `proj.description`. Once descriptions
  can be `""`, every description-less project collides on the single `""` key and injects
  a meaningless entry into the map that the anti-fabrication gate reads
  (`src/agents/validation.py:73`). Skip falsy `description`/`bullet`/`skill.name` values
  when building the map.
- **Fix 2 — item-level salvage in `extract_one`** (`src/agents/extraction.py`). Switch to
  `with_structured_output(SourceExtraction, include_raw=True)`, which returns
  `{"parsed", "raw", "parsing_error"}` and **surfaces** the `ValidationError` instead of
  raising it:
  - Happy path (`parsing_error is None`) → use `parsed`; behavior identical to today,
    including the existing `source`-overwrite loop and debug logging.
  - Failure path → read the raw tool-call args (`raw.tool_calls[0]["args"]`) and rebuild
    the `SourceExtraction` field by field, validating `experiences` / `projects` / `skills`
    **one element at a time** (`Model.model_validate(item)`), dropping the ones that fail
    and logging each at `WARNING` with its list index, its `name` if present, and the
    pydantic message. For this bug that keeps 27 repos and drops 3.
  - If salvage recovers nothing usable (no tool call, unparseable args, or every item
    rejected) → **re-raise the original error**. A silently empty profile is worse than a
    500.
  - The strict `SourceExtraction` stays the tool schema handed to the model (it is what
    steers the output); the lenient handling exists only on the error path. With Fix 1 in
    place this path should rarely fire — it is defense-in-depth for the next malformed
    field, not the primary remedy.
- **Fix 2b — coarse source-level net** in `extract_source`
  (`src/agents/ingestion_graph.py:33-36`): wrap the per-source call so a hard failure
  (provider error, no parseable response at all) logs the source id and continues, but
  raise if **no** source survives. Explicitly *not* the mechanism that saves the repos —
  losing a source here still means losing the whole GitHub profile.
- **Config/env** — none. **API contract** — unchanged (no new fields, no new status codes);
  `/ingest` simply stops 500-ing on this input.

**Tests:**
- `tests/conftest.py` — `FakeLLM.with_structured_output(schema, include_raw=False)` must
  accept the kwarg and, when true, return the `{"parsed", "raw", "parsing_error"}`
  envelope (with a `raw` stub exposing `tool_calls`); existing callers unchanged.
- `tests/unit/test_schemas.py` (new or extended) — `Project(description=None)` → `""`;
  `Experience(bullets=None)` → `[]`; `TailoredCV` still rejects `null` (strictness kept
  where it matters).
- `tests/unit/test_extraction.py` — regression test reproducing the exact payload (a
  30-project list with `description=None` at indices 11/13/27 → all 30 survive with
  `""`); a genuinely malformed project is dropped while its siblings survive and the drop
  is logged; total salvage failure re-raises; the existing source-overwrite and
  skill-in-prompt tests still pass.
- `tests/unit/test_synthesis.py` — two description-less projects do not collide in
  `raw_source_map`, and no `""` key is emitted.
- `tests/unit/test_graphs.py` — one dead source is skipped and the run completes with the
  remaining sources; all-dead raises.

**Verification:** `pytest tests/unit/ -v` green (no regressions across Phases 1–1.d);
then re-run the failing command against the container —

```bash
curl -F "cv=@ThomasChoi-Trading-ML-20230910.pdf" -F "cv=@Thomas+Choi+Trading-20240708.docx" \
     -F "github_username=thomas-choi" -F "profile_id=thomas-main" -F "job_id=merge001" \
     192.168.0.212:8000/ingest
```

→ HTTP 200 with a `CareerProfile` whose projects include the previously-rejected repos
(empty `description`, other fields intact), `data/output/{run_id}/output.json` written,
and no `string_type` error in the logs.

**Branch:** `fix/extraction-null-tolerance`. **Docs to update on completion:**
`HISTORY.md` (new top entry), `TECHNICAL-DESIGN.md` §4 (nullable-field contract +
two-tier extraction resilience), `API-REFERENCE.md` (one-line note: no API change),
`OPERATIONS.md` (one-line note: no setup change), `PRODUCT-GUIDE.md` (partial extraction
is logged and salvaged, not fatal).

#### Phase 1.f — GitHub ingestion beyond personally-owned repos — **implemented 2026-07-21**

An enhancement to Phase 1. `fetch_github_profile` calls
`/users/{u}/repos?type=owner` (`src/tools/github_client.py:44`), which **by
definition** returns only repos under the personal username. Work done inside
organizations, and contributions to other people's repos, are invisible to the
profile — for many candidates that is the majority of their real engineering
output. Verified against the live API with a representative user: `type=owner`
→ 31 repos, **0** external; the same user has 3 public org/collaborator repos and
1052 merged PRs across repos such as `pallets/flask`, `pypa/pip`,
`readthedocs/readthedocs.org`.

**API surface (each endpoint below was verified live before being planned):**

| Source | Endpoint | Token | Notes |
|---|---|---|---|
| Org / collaborator repos | `GET /users/{u}/repos?type=all` | no | owner + member; `type=member` alone returns just the external ones |
| Public org memberships | `GET /users/{u}/orgs` | no | only orgs the user made public |
| Contributions to others' repos | `GET /search/issues?q=author:{u}+type:pr+is:merged` | no | per-PR `repository_url`, title, state; 10 req/min unauth, 30 auth |
| Contributed-repo list (richer) | GraphQL `user.repositoriesContributedTo(includeUserRepositories:false)` | **yes** | all-time, not owned by user, with description/language/stars in one call |
| Per-repo commit counts | GraphQL `contributionsCollection.commitContributionsByRepository` | **yes** | ⚠️ **defaults to the last 12 months** — must loop `from`/`to` per year for full history |
| Private / internal repos | `GET /user/repos?affiliation=...` | user's own token | **out of scope** — unreachable for a third-party username; see below |

`GET /search/commits?q=author:{u}` is **rejected**: it counts forks and mirrors
and reported 57,068 commits for a user with 778 real commit contributions.

- **Fix 1 — include org / collaborator repos.** `type=owner` → `type=all`, and
  partition the result by `repo["owner"]["login"]`: repos owned by `username` are
  *owned*, the rest are *member* repos. Fetch `/users/{u}/orgs` so the source text
  can name the organizations. Forks stay excluded (a fork is not evidence; the
  merged PR it produced is — see Fix 2).
- **Fix 2 — contributions to repos the user neither owns nor is a member of.**
  Two interchangeable providers behind one internal function, selected by token
  presence so the no-token path still improves:
  - **With `GITHUB_TOKEN`** — one GraphQL call for `repositoriesContributedTo`
    (repo name, description, primary language, stars) plus
    `commitContributionsByRepository` looped over the user's active years for
    per-repo commit counts.
  - **Without a token** — REST merged-PR search, aggregated per repo into a count
    plus the first *N* PR titles.

  Either way each external repo yields a **contribution scope** — "6 merged PRs;
  41 commits" — and the PR titles, which are the actual resume-grade evidence.
- **Fix 3 — attribution discipline (anti-fabrication).** Today every repo is
  rendered under a bare `## Repository: <name>` heading with its description and
  README excerpt (`src/tools/github_client.py:56-85`). Applied unchanged to
  `pallets/flask`, that reads as *the user's project* and invites synthesis to
  credit them with the whole framework — the exact failure
  `skills/anti-fabrication/SKILL.md` exists to prevent. Therefore the source
  document is restructured into three explicitly-labelled sections:
  `## Owned repositories`, `## Organization repositories (member of <org>)`, and
  `## Contributions to external repositories (not owned by the user)`. Repos in
  the third section carry their contribution scope and **no README excerpt** —
  a README describes the project, not the contribution. Correspondingly
  `skills/source-extraction/SKILL.md` gains one rule: a contribution to a repo the
  user does not own is evidence of *that contribution*, never of authorship or
  ownership of the project.
- **Fix 4 — call and token budget.** Every repo currently costs 2 extra calls
  (languages + readme) and up to 1500 README chars, and `MAX_REPOS = 30` truncates
  by `updated` — which would silently drop the most interesting external repos.
  So: README + languages are fetched **only** for owned and org-member repos;
  external repos are sorted by contribution count (not `updated`) and capped by a
  separate `MAX_EXTERNAL_REPOS`; the merged-PR search is paged once, not
  exhaustively. A 403/429 from the search endpoint degrades to "owned + org repos
  only" with a `WARNING`, never a failed ingest.
- **Private / internal org repos — explicitly out of scope, and documented as
  such.** They are reachable only when `GITHUB_TOKEN` is *the user's own* token
  carrying `repo` scope with org SSO authorized, via
  `GET /user/repos?affiliation=owner,collaborator,organization_member`. Since
  `/ingest` takes a bare `github_username` and the server token is an operator
  credential, silently returning private repos for whichever username is typed
  would be wrong. Accepting a caller-supplied token is deferred (it is a
  credential-handling decision, not a GitHub-API one).
- **Config/env** — `GITHUB_INCLUDE_CONTRIBUTIONS=true` (kill switch for the extra
  search/GraphQL calls) and `GITHUB_MAX_EXTERNAL_REPOS=15`, added to
  `src/config.py` and `.env.example`. `GITHUB_TOKEN` stays optional but its
  description changes: it now unlocks richer contribution data, not just rate
  limits. **API contract** — unchanged; `/ingest` takes the same
  `github_username` and returns the same `CareerProfile`, with more of it
  populated.

**Tests:** `tests/unit/test_github_client.py` — extend the existing
`httpx.MockTransport` handler (no network) to serve `type=all` with a mixed
owned/org payload, `/users/{u}/orgs`, and a `/search/issues` page; assert the
three section headings appear, that an org repo is attributed to its org, that an
external repo shows its merged-PR count and titles but **no README excerpt**,
that forks are still excluded, and that a 403 on search still yields a document
containing the owned repos. A token-present case stubs the GraphQL POST and
asserts the contributed-repo list is used instead of the search path.
`tests/unit/test_extraction.py` — a source document containing an external-repo
section does not produce a `Project` attributed to the user (the anti-fabrication
invariant, mocked LLM asserting the prompt carries the not-owned framing).

**Verification:** `pytest tests/unit/ -v` green (no regressions across
Phases 1–1.e); then, against the container, `POST /ingest` with
`github_username=thomas-choi` → the returned `CareerProfile` includes work from
repos outside `thomas-choi/*`, each external item's `source` traceable to
`github:thomas-choi`, and `data/sources/{run_id}/github/github.json` showing the
three labelled sections. Re-run with `GITHUB_INCLUDE_CONTRIBUTIONS=false` → the
document degrades to owned + org repos only. Unset `GITHUB_TOKEN` → the REST
search path produces a comparable (smaller) contribution list.

**Branch:** `feat/github-org-contributions`. **Docs to update on completion:**
`HISTORY.md` (new top entry), `TECHNICAL-DESIGN.md` §3 (GitHub source coverage +
the owned/member/contributed attribution contract), `OPERATIONS.md` (two new env
vars; `GITHUB_TOKEN` rationale; GitHub rate-limit note), `PRODUCT-GUIDE.md` (org
and open-source contributions now appear in the profile; private repos do not and
why), `API-REFERENCE.md` (one-line note: no API change).

#### Phase 1.g — Private org membership + "access is not contribution" — **implemented 2026-07-21**

Follow-up to 1.f, prompted by reviewing its live output. Two GitHub behaviours
invalidated assumptions 1.f was built on:

1. **`GET /users/{u}/orgs` lists public memberships only, and private is the
   default.** It returned `[]` for `thomas-choi` while he belongs to 5 orgs. The
   consequence was not just a gap: 14 repos belonging to his *own companies* had
   been labelled "external contributions **not owned by the user**", inverting
   the attribution 1.f existed to protect. 1.f's premise that `GITHUB_TOKEN` is a
   third-party operator credential was also false — `GET /user` shows the
   configured token is the ingested user's own.
2. **`affiliation=collaborator` returns every repo the user was ever invited
   to** — 88 for this account, with commits in exactly 1.

**Implemented:** a self-token path (`GET /user` identity check → `/user/orgs` +
paged `/user/repos?affiliation=owner,organization_member,collaborator`), gated so
a token belonging to anyone but the ingested username never reaches a viewer
endpoint; a commit probe (`GET /repos/{full}/commits?author={u}`, evidence-first,
budget-bounded) that every non-owned repo must pass; and an org cap that seeds
one repo per organization before filling by recency, so an old employer is not
evicted by a busy current one. GraphQL `contributionsCollection` was evaluated as
the sole contribution filter and rejected (8 of 26 true positives — it counts
default-branch commits under a matching account email only).

**Config/env:** `GITHUB_INCLUDE_PRIVATE=true`, `GITHUB_MAX_CONTRIBUTION_PROBES=150`,
`GITHUB_MAX_ORG_REPOS=20`. **API contract** — unchanged.

**Result:** 5 org memberships found (was 0); 20 org repos across 5 employers from
66 candidates (was 2); 18 private repos included; external section legitimately
empty for this user.

## Phase 2 — LinkedIn export ingestion (design doc §12 step 5) — **implemented 2026-07-21**

1. `src/tools/linkedin_export.py` — accept the official LinkedIn data-export ZIP (or individual CSVs): parse Positions, Education, Skills, Certifications, Recommendations into `SourceDocument`s with `structured_fields`. **No scraping** (ToS), exactly per design doc §3.
2. Extend `POST /ingest` to accept a `linkedin_export` ZIP upload; register the source in the ingestion graph (extraction prompt gains a LinkedIn variant that trusts `structured_fields` over raw text).
3. Synthesis already handles multi-source dedupe/conflicts — extend unit tests to cover LinkedIn-vs-CV conflicts (same job, different dates → appears in `conflicts`).

**Tests:** `tests/unit/test_linkedin_export.py` (fixture ZIP/CSVs), extended `test_synthesis.py` conflict cases, extended `test_api.py` upload case.

**As implemented:** one `SourceDocument` per upload (`source_type="linkedin"`,
`id="linkedin:<filename>"`) carrying the exported rows in `structured_fields`
*and* a deterministic Markdown rendering in `raw_text`; both are sent to the
extractor, with the records declared authoritative via a `{structured}` slot
that stays empty for prose sources (so their prompt is byte-identical to
Phase 1 — no graph branch was needed). Two real-export quirks the design had
not anticipated: section files are matched on a **normalized** stem
(`Recommendations_Received.csv` ≡ `Recommendations Received.csv`), and the
header row is **located by its columns**, because LinkedIn prefixes several
CSVs with a free-text `Notes:` preamble. An export with no recognized section,
a corrupt ZIP, or a non-`.zip`/`.csv` upload → **400**, after the raw upload is
archived under `data/sources/{run_id}/linkedin/` (archive-before-parse, as for
CVs). `skills/source-extraction/SKILL.md` gained the two attribution rules the
export makes necessary: profile skills are self-asserted (never promoted into
achievements) and recommendations are third-party statements (never restated as
the person's own claims). No new env vars, no new dependencies. Suite: 128
unit tests green.

## Phase 3 — Document Agent: rendering + cover letter (design doc §9, §1) — **implemented 2026-07-21**

1. `src/tools/docx_renderer.py` + `src/agents/document.py` — pure rendering (no LLM) of `TailoredCV` → `.docx` from a bundled template (name/contact header, summary, experiences, projects, skills); PDF via `libreoffice --headless` in the Docker image (add to Dockerfile).
2. Add `render_document` node to the tailoring graph after `validate_cv` (skipped when validation flags exist and caller hasn't approved).
3. **Cover letter (optional output per design doc §1):** `generate_cover_letter` prompt in tailoring agent, same no-fabrication constraints, returns `CoverLetter` schema; rendered by the same document agent.
4. API: `POST /tailor` gains `render: bool` + `cover_letter: bool` flags; new `GET /document/{tailor_id}` returns the .docx/.pdf file.

**Tests:** `tests/unit/test_docx_renderer.py` (render fixture `TailoredCV`, re-open with python-docx and assert content/ordering), `test_document_agent.py` (skip-on-flags behavior), cover-letter prompt unit test (mocked LLM), extended API tests. PDF conversion covered by an integration test (needs LibreOffice, runs in Docker).

**As implemented:** the render decision and the layout are separate modules —
`src/agents/document.py` owns `skip_reason()` (the gate) and
`src/tools/docx_renderer.py` only draws, so neither can be tested through the
other. Three things the plan had not settled:

- **Approval needed a request field.** "Skipped when validation flags exist and
  the caller hasn't approved" has no meaning without a way to approve, so
  `POST /tailor` gained `approve_flagged` alongside `render`/`cover_letter` —
  otherwise a flagged run could never render at all in Phase 3.
- **`TailoredCV` has no name or contact**, so the renderer takes them from the
  `CareerProfile` (`render_cv(cv, path, name, contact)`); the schema was left
  alone rather than duplicating identity onto every tailored CV.
- **"A bundled template" became an optional one.** `DOCX_TEMPLATE` points at a
  base `.docx` supplying styles/letterhead and the renderer always *appends*
  content, so no placeholder-substitution engine exists; unset, python-docx's
  default template is used, and a template lacking `Heading 1`/`List Bullet`
  degrades to bold/plain paragraphs instead of raising.

Also added beyond the plan: `src/utils/document_store.py` (third store, keyed by
`tailor_id`, with filenames fixed per kind/format so a download cannot escape
its directory, plus a `tailor.json` provenance copy) and a `cover-letter`
SKILL.md composed with `anti-fabrication`, per the Phase 1.b pattern. PDF
conversion runs LibreOffice with a throwaway `-env:UserInstallation` profile
(HOME is not reliably writable in a container) and degrades to docx-only on a
missing/failing binary. Suite: 166 unit tests green; the PDF integration test
passes inside the built image.

## Phase 4 — Review UI + human-in-the-loop (design doc §10 frontend, §8 interrupt, §11 guardrails) — **implemented 2026-07-21**

1. `frontend/` — React + Vite + TanStack Query. Three-panel flow per design doc §10:
   - **Sources panel:** upload CV/LinkedIn ZIP, GitHub username, free text; live SSE progress.
   - **Profile panel:** review/edit `CareerProfile`, resolve `conflicts` explicitly (writes new version via `PUT /profile/{id}`).
   - **Tailor panel:** paste job post → side-by-side diff of original vs. tailored bullets, `needs_review` flags highlighted, approve/reject each flagged item, then trigger render + download.
2. **Human review checkpoint server-side:** add a `MemorySaver` checkpointer to the tailoring graph and an `interrupt()` between `validate_cv` and `render_document`; new endpoints `GET /tailor/{tailor_id}/review` (pending flags) and `POST /tailor/{tailor_id}/resume` (approvals in → graph resumes to render). This completes design doc §11: no CV is rendered without the person seeing flagged items.
3. Serve the built frontend from FastAPI (`StaticFiles`) so it stays one container; multi-stage Dockerfile (node build stage → python runtime stage).
4. **Adopt `fund_models/agent_base.py` for the tool-calling review node (deferred from Phase 1.b):** the human-in-the-loop resume step is the first genuinely *agentic* (tool-calling) node, so it is implemented as an `AgentBase`/`DeepAgentMixin` subclass. This is where the rest of the FUND skill machinery finally earns its place — `AgentBase._load_skills`/`get_skills_context` load the same `skills/` directory, and `make_load_skill_tool` registers the runtime `load_skill_from_fs` tool so the node can pull a full skill body (e.g. `anti-fabrication`) on demand during the review loop, rather than the deterministic per-node resolution used by the Phase 1.b structured nodes. The Phase 1 nodes stay as functional `make_llm` nodes; only the new agentic node subclasses `AgentBase`.

**Tests:** frontend unit tests with vitest (panel state, diff view, flag approval flow); backend `test_review_flow.py` — interrupt fires on flags, resume renders, no-flag runs skip straight to render; API tests for the two new endpoints; `test_review_agent.py` — the `AgentBase` review node loads skills and its `load_skill_from_fs` tool returns a known skill body.

**As implemented:** the plan's four items landed as written; four things it had
not settled:

- **A decision needed a shape.** "Approvals in → graph resumes" says nothing
  about *what* an approval does. Approving each flagged item individually is
  the only version that respects the person: `ReviewDecision.approvals` maps a
  stable `ReviewItem.id` to keep/remove, and **anything not approved is removed
  from the CV** rather than the whole run being lost. An item left unanswered
  counts as not approved — silence cannot be consent for a claim nothing could
  trace.
- **Prose leaks.** Removing a claim from `highlighted_skills` left it asserted
  in the tailored `summary` ("proficient in … Docker") — caught in a live run
  against the container, not by a test. Pruning now also drops summary
  sentences naming a rejected term and falls back to the profile's headline
  when the tailored one does. The underlying hole stays open and is recorded:
  the validation gate never inspects prose at all.
- **The cover letter had to move.** It was written before the review, so a
  rejected bullet could reappear in the letter. Its conditional edge moved from
  `validate_cv` to `human_review`.
- **The review checkpoint is two nodes, not one.** LangGraph re-runs an
  interrupted node from the top when it resumes, so a single `human_review`
  node would re-pay for the reviewer's brief (an LLM call) on every resume.
  `prepare_review` does everything with a cost or a side effect and completes;
  `human_review` holds only the `interrupt()` and the decision handling.
- **`interrupt()` needs somewhere to pause.** A module-level `MemorySaver`
  shared by every compiled graph (`thread_id = tailor_id`), because the resume
  arrives on a later HTTP request. In-process: a restart loses pending resumes
  (`409`), so the `ReviewRequest` is archived to
  `data/documents/{tailor_id}/review.json` before pausing — the record survives
  even when the ability to continue does not.

Also beyond the plan: `Conflict.resolution` (the review UI records *which*
value the person chose, keeping the disagreement), a `.dockerignore`, and
`REVIEW_MODEL` / `REVIEW_AGENT_ENABLED` / `REVIEW_MAX_TOOL_ITERATIONS` /
`FRONTEND_DIR`. `ReviewAgent` overrides `AgentBase.get_llm` onto this project's
`make_llm` — FUND's version sends a `temperature` current Claude models reject,
and `make_llm` is the single mock point the test suite relies on. Suite: 205
unit tests + 33 vitest tests green; the full pause → review → partial approval
→ render path verified against the running container.

---

## Phase 5 — Multi-source UI hardening (findings from the first end-to-end UI run) — **planned**

Found by driving the Phase 4 UI end to end on 2026-07-21 with a real set of
inputs: one `CV.docx`, one `CV.pdf`, one GitHub username, one LinkedIn data
export. Three defects, each diagnosed below with the evidence that proves it —
re-read this before touching code, the root causes are not what the symptoms
suggest.

### Evidence from the failing run (`run_id = ui-mrvl80oa-udexcp`)

`logs/app.log` around the GitHub extraction:

```
extract[github:thomas-choi]: type=github, input 48959 chars, model=deepseek-v4-flash
WARNING structured output failed to validate, attempting item-level salvage: None
ERROR   extract[github:thomas-choi]: no parseable tool-call arguments to salvage from
ERROR   extraction failed for source github:thomas-choi: ... returned no usable output
DEBUG   ** Synthesizing profile from 2 extractions
```

Three sources went in, two extractions came out, and `/ingest` still returned
**HTTP 200** with a success banner in the UI. `data/profiles/thomas-new-1/v1.json`
has 6 experiences, 60 skills and **0 projects**. The same GitHub source extracts
fine on its own (`data/profiles/github0001p/` → 28–50 projects), so this is
output-size fragility, not a hard bug: ~49k chars in, ~50 repos of structured
output back, and the model returned a message with **no tool call at all**
(both `parsed` and `parsing_error` were `None`, so the item-level salvage in
`extraction._salvage` had nothing to work with).

### 5.a — Per-request GitHub token — **implemented 2026-07-21**

**Problem.** `src/tools/github_client.py::_headers` builds auth from the
module-global `config.GITHUB_TOKEN`, read once at import; `_viewer_login` uses
the same global to decide whether the token is a "self-token" (which unlocks
private repos and private org memberships). One process therefore serves
exactly one token — ingesting a second username with *their* token means
editing `.env` and restarting.

1. `src/tools/github_client.py` — add an explicit `token: str | None = None`
   parameter to `fetch_github_profile`, threaded down into `_headers(token)`,
   `_viewer_login(client, token)`, `_graphql(...)` and `_gather_evidence(...)`.
   Resolve as `token or config.GITHUB_TOKEN` at the top of
   `fetch_github_profile` so env-only deployments behave exactly as today. The
   `is_self` determination then happens per request, so user B's token unlocks
   B's private repos without a restart, and a third-party token still never
   reaches the viewer endpoints.
2. `src/api/routes.py::ingest` — add `github_token: str | None = Form(default=None)`
   and pass it to `fetch_github_profile`. The token is a **secret in transit
   only**: it must not appear in `manifest.json`, not in the archived GitHub
   source document, and not in any log line (the existing
   `github[%s]: token viewer=%s` debug logs the resolved login, which is fine).
3. `frontend/src/panels/SourcesPanel.tsx` + `lib/api.ts` — a
   `type="password"` "GitHub token (optional)" field under the username, held
   in component state only (**no localStorage**), appended to the `FormData` as
   `github_token` only when non-empty. Helper text: a token for the username
   being ingested also unlocks their private repos and org memberships; a token
   for anyone else only raises rate limits.

**Tests:** `tests/unit/test_github_client.py` — explicit token overrides
`config.GITHUB_TOKEN`; a token whose viewer login ≠ the ingested username never
calls `/user/repos`. `tests/unit/test_api.py` — the form field reaches
`fetch_github_profile` and appears nowhere in the written manifest.
`frontend/src/__tests__/SourcesPanel.test.tsx` — the field is `type="password"`
and is omitted from the request body when blank.

### 5.b — Multiple CV / export entries — **implemented 2026-07-21**

Two independent defects produce the same symptom (a second file silently
disappears):

1. **UI replaces instead of accumulating.** `SourcesPanel.tsx` does
   `setCvFiles(Array.from(event.target.files ?? []))` on every `change`, so
   picking `CV.docx` and then `CV.pdf` in a second click drops the first. Fix:
   append to the existing array, de-duplicate on `name+size+lastModified`,
   render the staged files as a list with a per-file remove button, and set
   `event.target.value = ""` after reading so re-picking the same file fires
   `change` again. Apply the same fix to the `linkedin_export` input.
2. **Backend filename collision.** `run_store.save_source_file` writes to
   `data/sources/{run_id}/{category}/{filename}`, so two uploads with the same
   name overwrite each other; worse, `routes._load_upload` derives
   `doc.id = f"{source_type}:{filename}"`, so the two sources also collide as
   source ids and corrupt `CareerProfile.raw_source_map` traceability. Fix:
   `save_source_file` de-duplicates on collision (`CV.docx` → `CV-2.docx`,
   `CV-3.docx`, …) and returns the path actually written; `_load_upload` and
   `_load_linkedin_export` derive `doc.id` from `stored.name` rather than the
   uploaded `filename`, so two same-named CVs stay distinct end to end.

The API already accepts `list[UploadFile]` for both `cv` and `linkedin_export`
— no signature change is needed.

**Tests:** `tests/unit/test_run_store.py` — same name twice → two files, two
paths. `tests/unit/test_api.py` — two same-named CVs → two archived files, two
distinct source ids in the manifest. `SourcesPanel.test.tsx` — two successive
picks accumulate; remove drops one; re-picking a removed file re-adds it.

**As implemented (5.a + 5.b):** both landed as written. Three things the plan
had not settled:

- **Reading the pick and clearing the input are order-dependent.** Setting
  `event.target.value = ""` empties `event.target.files`, and a React state
  updater runs *after* the handler returns — so the first version, which read
  `event.target.files` inside the updater, staged nothing on the second pick.
  The pick is read into a local before the clear. The accumulate test caught
  this, not review.
- **`anyio.to_thread.run_sync` takes no keyword arguments**, so the token
  reaches `fetch_github_profile` via `functools.partial`.
- **"Not in the manifest" was worth testing literally.** The token test walks
  every file written under `data/` and asserts the secret is in none of them,
  rather than checking the one file it was expected to leak into.

Also: `save_source_file`'s docstring now states that the returned path is not
always `{category}/{filename}` — a caller deriving an id from the name it passed
in is exactly the bug 5.b fixed. `tests/conftest.py::build_sample_docx` gained a
`name` argument so two uploads can be told apart by content. Suite: 213 unit +
40 vitest green.

### 5.c — GitHub extraction: per-repo isolation and reporting — **implemented 2026-07-22**

**Decision (2026-07-21):** handle this at the *extraction* layer only. Report
each failed repo in the UI by name with a short reason, keep only the good repo
content in the archived GitHub source, and synthesize the profile from the
survivors. **`src/agents/synthesis.py` is explicitly out of scope for this
phase** — it still funnels every project through one LLM call that must re-emit
them all, which is the same output-size fragility one stage later; revisit only
if it demonstrably drops data once extraction is reliable.

1. **Split by repo.** New helper (e.g. `src/tools/github_client.py::split_repo_sections`
   or a small `src/agents/github_chunks.py`) that segments the rendered GitHub
   document on its `### Repository: owner/name` and external-contribution
   boundaries. Each chunk must carry **its tier heading and preamble** (the
   "Owned repositories" / "Organization repositories (… owner)" /
   "Contributions to external repositories" blocks written by
   `fetch_github_profile`), because `skills/source-extraction/SKILL.md` decides
   ownership-vs-contribution attribution from exactly that labelling. A chunk
   that loses its heading will be mis-attributed as authorship.
2. **Batch, then isolate.** In `src/agents/extraction.py`, a `source_type ==
   "github"` document is extracted in batches of `GITHUB_REPOS_PER_EXTRACTION`
   repos (new env var, default 10) instead of one giant call. When a batch
   fails, retry it **one repo at a time** so the failure is attributed to a
   specific repo rather than losing all 50 — this is precisely the failure the
   run above hit. Merge the per-batch `SourceExtraction`s into one (concatenate
   the list fields; `name`/`headline`/`contact` take the first non-empty).
3. **Prune the archive.** Repos that fail even in isolation are dropped from
   the source document. `data/sources/{run_id}/github/github.json` is rewritten
   after extraction to hold **only the repos that reached the profile**, and
   the as-fetched document is preserved next to it as `github.raw.json` with
   its own manifest entry — the audit trail of what GitHub actually returned
   must not be lost to the pruning. Do the rewrite in the node that already
   owns run-store I/O (`store_profile`), fed by new `IngestionState` keys, so
   file writes stay in one place.
4. **Report to the UI.** Add `source_errors: list[dict]` to `IngestionState`
   (`{"source": "github:<user>", "repo": "owner/name", "reason": "<short>"}`),
   returned from `POST /ingest` and published as a `warning` SSE event.
   `SourcesPanel.tsx` renders a "Repos skipped" list with repo name + reason.
   A run that silently lost a whole source must never again render as a clean
   success — that is what made this bug expensive to find.
5. **Real diagnostics.** `extraction._parse_response` / `_salvage` currently log
   the failure as literally `: None`. Log `finish_reason`,
   `response_metadata`/`usage_metadata` and a truncated content preview when
   there is no parseable tool call, so the next occurrence is readable from the
   log alone.

**Tests:** `tests/unit/test_extraction.py` — a multi-repo GitHub document is
split into batches with tier headings intact; a batch failure isolates to the
offending repo and the survivors still extract; merged extraction equals the
single-call result on a document small enough for one batch.
`tests/unit/test_graphs.py` — `source_errors` propagates through the ingestion
graph and the pruned/raw GitHub archives are both written.
`tests/unit/test_api.py` — `source_errors` appears in the `/ingest` response.
`SourcesPanel.test.tsx` — the skipped-repo list renders on a partial-success
response.

**As implemented:** all five items landed as written. What the plan had not
settled:

- **The split had to be byte-exact, not just correct.** `render_repo_document(
  *split_repo_sections(text)) == text` is the property that makes pruning
  trustworthy: a run that drops nothing must leave `github.json` unchanged, so
  any diff in the archive means a repo really was dropped. The spans therefore
  tile the document rather than being re-assembled from parsed parts.
- **A README can forge a section boundary** — and doesn't, only because
  `_render_repo` already quotes excerpts with `> `. That was load-bearing by
  accident before this phase; it is now covered by a test.
- **`extract_one` needed a return type.** Errors and the pruned document have to
  reach two different places (the API response, and `store_profile`'s file
  writes), so it returns an `ExtractionResult` instead of a bare
  `SourceExtraction`. Every caller and test was updated.
- **`MAX_REPOS = 30` still caps the owned tier**, so the 50-repo case that
  triggered this phase actually arrives as 30. The batching is what removes the
  fragility; the cap is a separate, unchanged decision.
- **The success banner was part of the bug.** Listing skipped repos is not
  enough if the headline still reads "Profile ready" — it now reads "ready, with
  N skipped", because the indistinguishability from a clean run is what made
  this expensive to find.

Suite: 230 unit + 43 vitest green. Also verified end-to-end with only the LLM
faked (routes → graph → extraction → splitter → run_store all real): 30 repos in,
1 poisoned, 29 in the profile, `github.json` holding 29 and `github.raw.json`
holding 30, both indexed in `manifest.json`.

### Env vars added in Phase 5

- `GITHUB_REPOS_PER_EXTRACTION` (default `10`) — repos per extraction call for
  a GitHub source; smaller = more calls, less output-truncation risk.
- `GITHUB_TOKEN` is **unchanged but demoted** to a fallback: the per-request
  `github_token` form field wins when supplied.

### Note recorded, not changed (operator config)

The failing run used `deepseek-v4-flash` at `temperature=0.9` and
`max_tokens=16384` for **every** stage. Structured-output stages (extraction,
synthesis, validation) want a low temperature; sampling a tool call at 0.9 makes
"no tool call returned" markedly more likely. Record this as guidance in
`OPERATIONS.md`; **do not** change the user's `.env` and do not add a
per-stage temperature knob in this phase.

### Docs to update (mandatory per CLAUDE.md)

- `TECHNICAL-DESIGN.md` — batched per-repo GitHub extraction, `source_errors`
  propagation, the dual `github.json` / `github.raw.json` archive.
- `API-REFERENCE.md` — `github_token` form field on `POST /ingest`,
  `source_errors` in the response, the `warning` SSE event.
- `OPERATIONS.md` — `GITHUB_REPOS_PER_EXTRACTION`, token now per-request with
  env as fallback, the low-temperature guidance above.
- `PRODUCT-GUIDE.md` — multi-file staging, per-username tokens, visible
  skipped-repo reporting.
- `HISTORY.md` — one entry per change, newest first.

### 5.d — The skipped repo was a bad *draw*, not a bad repo — **implemented 2026-07-26**

**Reported (2026-07-26):** building profile `full-content-1` showed `Skipped 1 —
thomas-choi/myFinData — extraction[github:thomas-choi] returned no usable
output`. Phase 5.c did its job — 55 of 56 repos landed and the loss was named —
but the diagnosis was wrong: nothing was wrong with that repository.

**Measured, not assumed.** Re-issuing that repo's own single-repo document
against the configured `deepseek-v4-flash` returned valid tool arguments on **40
of 42 attempts**. The two failures carried a *complete* payload with one extra
`}` (`JSONDecodeError: Extra data`). LangChain files such a call under
`raw.invalid_tool_calls` and leaves `raw.tool_calls` empty, and `_tool_call_args`
read only the latter — so a 99%-intact answer was thrown away, and with one
attempt per repo there was no second draw.

The same run also lost `thomas-choi/playbook` **silently**: its list fields came
back JSON-encoded as strings (`projects='[{"name": "playbook", …}]'`), salvage
dropped every field, `attempted` stayed 0 so the "recovered nothing" guard never
fired, and an extraction holding only a name was returned as a success. It is
absent from the 36 projects in `full-content-1` and absent from `source_errors` —
exactly the indistinguishability Phase 5.c set out to remove, one layer lower.

1. **Read both LangChain lists** and repair a malformed argument string with
   `json.JSONDecoder().raw_decode` (first complete object wins, trailing junk
   ignored).
2. **Decode JSON-encoded list fields** before validation.
3. **Never return a silently empty extraction** — dropping every content field
   raises, so it reaches the retry and then the reported skips.
4. **Re-ask up to `EXTRACTION_MAX_ATTEMPTS` (3)**, on parse/validation failures
   only. A draw that lost whole fields is also re-asked, kept as a floor.
5. **Say what actually happened** in the log: `invalid_tool_calls=N (args=…
   chars, error=…)` beside `tool_calls=N`.

**This reverses the Phase 5.c deferral above:** temperature is now tiered per
stage (`EXTRACTION_TEMPERATURE`, `SYNTHESIS_TEMPERATURE`, `TAILORING_TEMPERATURE`,
`VALIDATION_TEMPERATURE`, `COVER_LETTER_TEMPERATURE`, `REVIEW_TEMPERATURE`, each
falling back to `LLM_TEMPERATURE`), because one global value cannot serve
transcription and writing at once. The knob only makes bad draws rarer — items
1-5 are what make a run correct — and **the user's `.env` values are still not
changed by this phase**, as decided in 5.c.

Verified live after the fix: 15/15 single-repo extractions of `myFinData` clean
(3 repairs and 1 re-ask absorbed en route), and a full 56-repo run produced 56
projects / 252 skills with `errors=[]`, both `myFinData` and `playbook` present.

---

## Phase 6 — UI state lifecycle and profile visibility (findings from the Phase 5 UI run) — **planned**

Four defects reported on 2026-07-22 after driving the post-Phase-5 UI. Two are
about **state that never gets cleared**, one is about **a transient failure
destroying loaded data**, and one is about **data the profile holds but the
screen never draws**. None of them are backend bugs — every one was reproduced
or ruled out against a live API before being written down.

### Evidence gathered before planning

- `GET /profile/CVs-Only` → **HTTP 200, 31,829 bytes**;
  `GET /profile/github-only` → **HTTP 200, 34,594 bytes**. The store, the route
  and both stored profiles are healthy.
- Headless-Chrome (CDP) replay of "type an id → click Load" against **both**
  deployment shapes — the built bundle served by the API (`main.py` mounts
  `dist/` at `/`) and the Vite dev server proxying to the API — issues **exactly
  one** `GET /profile/CVs-Only`, gets 200, and the panel is still showing the
  profile at t+0.5s, +1s, +2s and +4s. **The load path itself is not broken**;
  the reported failure is a *second, later* request that fails only in the
  reporter's environment (see 6.c).
- `data/profiles/github-only/v2.json` holds **56 `projects`**, every one with
  `source: "github:thomas-choi"`, alongside 5 experiences and 52 skills. The
  repos are in the profile. `ProfilePanel.tsx` has no `projects` markup at all —
  nor `education`, `certifications` or `contact` (see 6.d).

### 6.a — A Reset button that clears the whole screen — **implemented 2026-07-22**

**Problem.** There is no way to start over short of reloading the browser. Every
piece of session state is component-local and unreachable from the parent:
`App.tsx` owns `profileId` / `profileIdInput`; `SourcesPanel` owns the staged CV
and LinkedIn files, `githubUsername`, `githubToken`, `freeText`, `profileId`,
`progress`, `liveWarnings` and its mutation result; `ProfilePanel` owns `draft`
and its save mutation; `TailorPanel` owns `jobPost`, `render`, `coverLetter` and
`result`. Passing a "cleared" prop down would mean threading a reset through
four components and a dozen `useState`s.

1. `frontend/src/App.tsx` — hold a `sessionKey` counter and render every panel
   with `key={sessionKey}`. Bumping it makes React unmount and remount the
   subtree, which discards **all** of the state above in one line and cannot
   drift as panels gain fields. Reset `profileId` and `profileIdInput` in the
   same handler.
2. Clear the query cache too — `useQueryClient().clear()` — otherwise the
   remounted `ProfilePanel` re-renders the previous profile instantly from
   cache; a "Reset" that leaves the old data on screen is worse than none.
3. The button is **destructive** (unsaved profile edits, a staged upload set,
   an entered token), so guard it with a `window.confirm`. Place it in the
   header next to the load form, `type="button"`, labelled "Clear everything".
4. Clearing the GitHub token field is part of the point, and comes free with
   the remount — `SourcesPanel` deliberately keeps it in state only.

**Tests:** `frontend/src/__tests__/App.test.tsx` (new) — with `confirm` stubbed
true, typing into the free-text box, loading a profile, then clicking "Clear
everything" leaves the active-profile line gone and the inputs empty; with
`confirm` stubbed false nothing changes.

### 6.b — Clearing the screen when a new profile is built — **implemented 2026-07-22**

**Problem.** "Build profile" starts a new profile but the previous one's output
stays on screen. Three distinct stale-state paths, all confirmed by reading the
components:

1. `ProfilePanel` sets `draft` only *when new data arrives*
   ([ProfilePanel.tsx:25-27](frontend/src/panels/ProfilePanel.tsx#L25-L27)), so
   between the id changing and the fetch landing the panel renders the **old
   profile's** headline, summary and conflicts under the **new** id.
2. `TailorPanel.result` is never reset on a profile change, so the tailored CV,
   the bullet diff, a pending review and the download links from the *previous*
   profile stay visible — and those links carry the old `tailor_id`, so they
   download the old CV.
3. `SourcesPanel` keeps the staged files after a successful run. Clicking
   "Build profile" again silently re-ingests the same CVs into another profile.

**Fix.** Split by what the state is *for*:

- **Downstream panels are keyed by the profile they describe.** Render
  `<ProfilePanel key={...} />` and `<TailorPanel key={...} />` with a key
  combining `sessionKey` and `profileId`. A new profile id remounts both, which
  fixes (1) and (2) together — no `useEffect` reset to keep in sync, and no
  window where old data is drawn under a new id.
- **Inputs clear on success, not on click.** In `SourcesPanel`'s `onSuccess`,
  clear `cvFiles`, `linkedinFiles`, `freeText`, `githubToken` and the "add to
  an existing profile" id, keeping the progress list and the outcome banner
  (including `skipped`) — a *failed* run must keep the user's staged files, or
  they re-pick every file after a 500.

**Tests:** `SourcesPanel.test.tsx` — staged files are gone after a successful
ingest and still staged after a failed one; the skipped/success banner survives
the clear. `App.test.tsx` — a tailor result rendered for profile A is absent
after the active profile becomes B.

**As implemented (6.b + 6.a).** Both landed as written — 6.b first, then 6.a on
top of it, as the sequencing note prescribes. Two things the plan had not
settled:

- **Sibling keys must be distinct.** `key={downstreamKey}` on both
  `ProfilePanel` and `TailorPanel` gives two children of one parent the same
  key; React then duplicates or omits them, and the first test run showed the
  *cleared* profile still on screen because of it. The keys are prefixed
  (`profile-`, `tailor-`, `sources-`) so each identifies one panel.
- **A cleared cache is a separate assertion from a remount.** `queryClient
  .clear()` is the only reason the profile does not flash straight back after
  the remount, so the test asserts the profile *name* is gone rather than just
  the active-profile line — the line disappears from `setProfileId(null)`
  alone, and would pass even with the cache left full.

Also: `githubUsername` is deliberately **not** cleared on success, unlike the
files, token, free text and target-profile id — re-running the same account
after adding a CV is a normal thing to do, and the field is not a secret.
Suite: 61 vitest green (from 55); the 230 Python unit tests are untouched and
still green.

### 6.c — "Could not load X: Failed to fetch" wipes a profile that loaded fine — **implemented 2026-07-22 (step 5 still open)**

**Problem, precisely.** The reported sequence — profile appears, then ~1s later
the panel is replaced by `Could not load CVs-Only: Failed to fetch` — is two
separate things, and only the second is a bug we can fix blind:

- `Failed to fetch` is a `TypeError` from `fetch` — a **transport** failure
  (connection reset, DNS, proxy hang-up, browser offline). It is never an HTTP
  status: a 404 would render `profile … not found` from FastAPI's `detail`.
  This did not reproduce against either deployment shape locally, so it is
  environment-specific (dev-server proxy to a remote/Docker API, VPN, or a
  wifi/sleep blip are the candidates).
- **Ours regardless:**
  [ProfilePanel.tsx:44-51](frontend/src/panels/ProfilePanel.tsx#L44-L51) checks
  `query.isError` **before** `draft`, so *any* failure — including a background
  refetch that React Query keeps the previous `data` through — erases a profile
  that is already loaded and possibly edited. A one-second network blip costs
  the user their work. The in-file comment justifies the ordering by the
  first-load case only; that case is `isError && !draft`.
- **Why a second request happens at all:** `main.tsx:11` sets only
  `refetchOnWindowFocus: false` and `retry: false`. The default `staleTime: 0`
  marks the response stale the moment it lands, so every new observer of
  `["profile", id]` refetches — and there are two observers, `ProfilePanel` and
  `TailorPanel`. `refetchOnReconnect` is still on by default, so any
  online/offline flicker refires the query, which matches the "a second later"
  timing. With `retry: false` the first blip goes straight to the error state.
  The comment above that config ("nothing is refetched behind their back") does
  not describe what it currently does.
- `getProfile` ignores the `AbortSignal` React Query passes its query function,
  so a *cancelled* request surfaces as a failure rather than being discarded.

1. `frontend/src/panels/ProfilePanel.tsx` — the fatal branch becomes
   `query.isError && !draft`. When a draft exists, render a non-destructive
   `role="alert"` banner above the still-editable profile ("Could not refresh …
   — showing the last loaded copy") with a **Retry** button calling
   `query.refetch()`.
2. `frontend/src/panels/TailorPanel.tsx` — same treatment for its
   `profileQuery`: today a failed profile fetch silently renders an **empty
   diff**, which reads as "nothing changed" rather than "the comparison is
   missing".
3. `frontend/src/main.tsx` — make the defaults match the intent: `staleTime`
   30s (profiles change only when this user changes them, and the save path
   already calls `invalidateQueries`), `refetchOnReconnect: false`, and
   `retry: 1` so a single transport blip retries instead of erroring.
4. `frontend/src/lib/api.ts` — thread React Query's `signal` into `getProfile`
   / `getReview` and into `request`, and wrap a caught `TypeError` as
   `Could not reach the API (<path>) — is the server running?`. The next report
   then distinguishes transport from HTTP without a devtools session.
5. **Still open, needs the reporter:** reproduce with the Network tab recording
   and note the failing request's URL, initiator and status ("(failed)" vs a
   code). Record the answer here — if it is the dev-server proxy dropping the
   connection to a remote API, the fix is in `vite.config.ts` (proxy
   `timeout`/`proxyTimeout` and an `error` handler that returns 502 instead of
   destroying the socket), not in the panels.

**Tests:** `ProfilePanel.test.tsx` — a query that succeeds and then fails on
refetch still renders the profile fields plus the banner, and Retry re-issues
the request; a query that fails on first load still renders the fatal message.
`api.test.ts` — a `fetch` that rejects with `TypeError` produces the
"could not reach the API" message; the abort signal is forwarded.

**As implemented.** Steps 1–4 landed as written; **step 5 is still open** and
needs the reporter (see below). What the plan had not settled:

- **The refetch had to be provoked by something real.** There is no "refresh"
  control to click, so the regression test uses the path that actually produces
  a second request: saving invalidates `["profile", id]`, and the invalidated
  refetch is the one made to fail. That is the same shape as the background
  refetch the bug reported, without simulating React Query's internals.
- **`TailorPanel`'s banner is conditioned on `!profileQuery.data`, not on
  `isError` alone.** React Query keeps the last successful data through a
  failed refetch, so the diff still draws from the copy it has; the warning
  belongs only to the case where there is genuinely nothing to compare
  against — which is exactly the case that used to render as an empty table.
- **The abort branch had to be excluded from the rewrite.** Wrapping every
  rejection as "could not reach the API" would relabel React Query's own
  cancellations as transport failures. Only a `TypeError` is rewritten;
  anything else (an `AbortError` `DOMException`) is rethrown untouched.
- `getReview` gained its `signal` parameter as specified even though nothing
  calls it today — `ReviewPanel` receives the review as a prop.

**Step 5 — still open.** The transport failure itself did not reproduce
locally against either deployment shape, so the environment-specific cause is
still unknown. What is needed from the reporter: reproduce with the Network tab
recording, and note the failing request's URL, initiator and status ("(failed)"
vs. a code). With the 6.c changes in place the message itself now
discriminates — `Could not reach the API (/profile/<id>) — is the server
running?` is transport, anything else is HTTP with FastAPI's `detail`. If the
answer is the dev-server proxy dropping the connection to a remote API, the fix
is `vite.config.ts` (proxy `timeout`/`proxyTimeout` plus an `error` handler
returning 502 instead of destroying the socket) and `OPERATIONS.md`, not the
panels.

### 6.d — GitHub projects (and education, certifications, contact) are never drawn — **implemented 2026-07-22**

**Problem.** `github-only/v2.json` holds 56 GitHub repos in `projects` — the
Phase 5.c work put them there correctly — but `ProfilePanel` renders only
`name`, `headline`, `summary_narrative`, `conflicts`, `experiences` and
`skills`. `projects`, `education`, `certifications` and `contact` have **no
markup anywhere in the frontend**. A GitHub-only ingest therefore looks like it
produced nothing, which is exactly the symptom Phase 5.c was supposed to have
made impossible to mistake. The same blindness reaches the tailored CV:
`TailoredCV.selected_projects` is validated (`validation.py:113`), can be
removed at review (`review.py:201`) and **is rendered into the `.docx`**
(`docx_renderer.py:140`) — but `TailorPanel` never displays it, so a person
approves a document containing projects they were never shown.

1. `frontend/src/panels/ProfilePanel.tsx` — add a **Projects** section after
   Experience: count in the heading, one entry per project with the name (an
   `<a href>` when `url` is set, `rel="noopener noreferrer"`), the description,
   the `technologies` as a muted list, and the `source` badge already used by
   experience entries. Muted "No projects" when empty, so an empty list is
   visibly empty rather than absent.
2. Same panel — small **Education**, **Certifications** and **Contact**
   sections. `education` is `list[dict]` in the schema with no fixed shape, so
   render its entries defensively (known keys first, then any remaining
   key/value pairs) rather than assuming a field set the extractor does not
   guarantee.
3. Long lists need to stay reviewable: 56 projects at full height buries the
   Save button. Render the first 10 with a "Show all 56" toggle; keep the
   toggle state local to the section.
4. `frontend/src/panels/TailorPanel.tsx` — render `selected_projects` in the
   result, in the same order as the `.docx`, so review matches the artefact.
5. `frontend/src/lib/diff.ts` — projects are currently outside the diff
   entirely. Extend `diffExperiences`'s sibling coverage with a project-level
   comparison (profile projects vs. selected ones: kept / dropped / not in
   profile), reusing the existing validation-flag lookup so a fabricated
   project is marked in the UI exactly as a fabricated bullet is.

**Tests:** `ProfilePanel.test.tsx` — a profile with GitHub projects lists them
with linked names and technologies, the toggle reveals the rest, and an empty
list renders the muted placeholder. `TailorPanel.test.tsx` — selected projects
appear in the result; `diff.test.ts` — a project present in the tailored CV but
absent from the profile is marked as flagged.

**As built.** 12 new vitest cases (55 green, from 43); the 230 Python unit tests
are untouched and still green. One thing the real data changed: `education`
entries from the CV extractor carry a `location`, so it joined the familiar-key
list rather than being pushed into the leftover line. Verified in headless
Chrome against the stored profiles rather than fixtures only — `github-only`
renders "Projects (56)", ten at a time, "Show all 56" expanding to 56, each
repo linked with `rel="noopener noreferrer"`; `CVs-Only` renders its 6 education
entries, 3 certifications and 4 contact fields. Step 5 (the project diff) landed
as `diffProjects`, keyed on the lower-cased name to match the server.

### Sequencing

6.d first (pure addition, no state semantics touched), then 6.b, then 6.a
(6.a's remount key subsumes 6.b's), then 6.c — its panel changes conflict with
6.b's remount work, so it lands on top rather than under.

### Docs to update (mandatory per CLAUDE.md)

- `PRODUCT-GUIDE.md` — the reset/clear behaviour, what survives a failed run,
  and that projects/education/certifications are now visible before download.
- `TECHNICAL-DESIGN.md` §10 — panel state lifecycle: what is keyed on the
  active profile, what the query cache holds, and the non-destructive refetch
  error rule.
- `API-REFERENCE.md` — no API change (frontend-only phase); record that line.
- `OPERATIONS.md` — only if 6.c step 5 ends in a `vite.config.ts` proxy change.
- `HISTORY.md` — one entry per change, newest first.

---

## Phase 7 — Accounts, passwordless auth and per-user isolation — **planned**

Full design in `TECHNICAL-DESIGN.md` §14 (§14.1–14.15). The build order is
7.a–7.e (§14.15). **7.a and 7.b are implemented (2026-07-22).** This section
details all five steps — the remaining work is **7.c (per-user roots), 7.d
(enforcement flip + non-path isolation), and 7.e (frontend)** — enough for a new
session to implement each without re-deriving the design from §14.

**Scope boundary for 7.a + 7.b.** *In:* a testable email sender, the on-disk
account/challenge/session store, the `/auth/*` endpoints, and R6 (no login
before confirmation). *Out (7.c–7.e):* per-user data roots, business-route
enforcement, the migration script, and the frontend. After 7.b the `/auth/*`
flow works end to end via the `file` mail backend, but `/ingest`, `/profile`
and `/tailor` are still unauthenticated and share one namespace.

**Two intentional deviations from a literal reading of §14**, both because the
thing they depend on does not exist until 7.c:

- §14.5's sequence diagram shows `POST /auth/verify` doing
  `mkdir data/users/{uid}/`. That belongs to **7.c** (per-user roots). In 7.b,
  verify creates the account record + session only; the data root is added when
  7.c introduces `config.user_root`.
- `AUTH_ENABLED` / `SINGLE_USER_EMAIL` (§14.10, §14.11) are **7.c** config —
  they only matter once the stores take a `user_id`. Do not add them in 7.b.

### 7.a — `src/utils/mailer.py` + mail config + `file` backend — **implemented (2026-07-22)**

Nothing else in Phase 7 is testable without a way to send mail that needs no
SMTP server, so this lands first (§14.9).

**New file `src/utils/mailer.py`.** One entry point
`async def send(to: str, subject: str, text: str, html: str | None = None) -> None`,
dispatching on `config.EMAIL_BACKEND`:

1. `file` (**default**) — build a MIME message (`email.message.EmailMessage`,
   set `From`/`To`/`Subject`, `.set_content(text)`, and `.add_alternative(html,
   subtype="html")` when `html` is given) and write a complete `.eml` into
   `config.EMAIL_OUTBOX_DIR`. Filename
   `f"{utcnow:%Y%m%dT%H%M%S%f}-{secrets.token_hex(4)}.eml"` so the newest sorts
   **last** (OPERATIONS.md tells the operator to open the newest file and read
   the code/link). Create the outbox dir on demand.
2. `console` — log subject + body at INFO via the existing logger
   (`logging.getLogger` per the module convention in `logging_setup.py`).
3. `smtp` — stdlib `smtplib` over STARTTLS (honour `SMTP_STARTTLS`), `login`
   only when `SMTP_USER` is set, `send_message`, `SMTP_TIMEOUT_S` on the
   connection. Run the blocking call in a worker thread via
   `anyio.to_thread.run_sync` — the same pattern the graph runs already use, so
   `aiosmtplib` is deliberately **not** added.

`send` is `async def` because it is called from async route handlers; the
`file`/`console` branches do trivial sync work inline, only `smtp` offloads to a
thread. **Send failures propagate** — never swallowed; the auth route turns them
into `502` (§14.9). No retry/queue in this phase.

**Config additions to `src/config.py`** (the mail rows of §14.10), following the
existing bool-parsing idiom used by `RENDER_PDF`:

| Variable | Default |
|---|---|
| `EMAIL_BACKEND` | `file` |
| `EMAIL_FROM` | `no-reply@localhost` |
| `EMAIL_OUTBOX_DIR` | `./data/auth/outbox` (a `Path`) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` | — / `587` / — / — |
| `SMTP_STARTTLS` / `SMTP_TIMEOUT_S` | `true` / `10` |

**Tests — `tests/unit/test_mailer.py`** (use the `data_dir`/`tmp_path` fixtures;
run the async `send` with `pytest-asyncio`, already a dependency):

- `file` backend writes a parseable `.eml` (round-trip with
  `email.parser.BytesParser`) whose body contains the given text; two sends
  produce two files and the newest sorts last.
- `smtp` backend drives a **mocked** `smtplib.SMTP` — assert `starttls`,
  conditional `login`, and `send_message` are called; no real socket.
- a backend that raises propagates the exception (the route-level `502` is
  covered in 7.b, not here).

**Docs to update:** `OPERATIONS.md` (mail env-var rows + the "read the newest
file in `data/auth/outbox`" note); `HISTORY.md` (one entry); one line in
`API-REFERENCE.md` noting "no API change — mailer utility only".

### 7.b — `src/utils/auth_store.py` + `src/api/auth_routes.py` + `deps.py` — **implemented (2026-07-22)**

The identity model, the challenge (code + link) and session lifecycles, and the
`/auth/*` routes with **R6 enforced**. **No enforcement on the business routes
yet** — that is 7.d.

**Schema additions to `src/models/schemas.py`** (§14.4). Add `User`,
`Challenge`, `Session`, and the request/response models `SignUpRequest(first_name,
last_name, email)`, `SignInRequest(email)`, `VerifyRequest(email=None, code=None,
token=None)`, `UserPublic(email, first_name, last_name)`. `User.email` /
`SignUpRequest.email` use `EmailStr`, which requires adding **`email-validator`**
to `requirements.txt`. Field set per §14.4:

- `User`: `email` (normalized — the user-id, R4), `display_email`, `first_name`,
  `last_name`, `email_verified=False`, `created_at`, `verified_at=None`,
  `last_login_at=None`.
- `Challenge` (stored at `auth/challenges/{lookup}.json`): `email`, `purpose`
  (`Literal["signup","signin"]`), `method` (`Literal["code","link"]`),
  `attempts=0`, `created_at`, `expires_at`, `consumed_at=None`.
- `Session` (stored at `auth/sessions/{sha256(cookie)}.json`): `email`,
  `created_at`, `expires_at`, `last_seen_at`.

**New file `src/utils/auth_store.py`** — pure filesystem layer, **no FastAPI
imports**. Roots under `config.DATA_DIR / "auth"`: `users/`, `challenges/`,
`sessions/`. (The per-user `data/users/{uid}/` tree is 7.c — do not create it
here.) Helpers and their §14 anchors:

- `normalize(email) -> email.strip().lower()`; `uid(email) ->
  sha256(normalize(email)).hexdigest()` (§14.3). Never write the raw address
  into a path.
- **Users.** `create_user(first_name, last_name, email) -> User` via
  `open(users/{uid}.json, "x")` — the `O_CREAT|O_EXCL` atomic account claim
  (§14.3); `FileExistsError` is the "account exists" signal, no separate email
  index. `load_user(email)`, `mark_verified(email)`.
- **Challenges.** `mint(email, purpose, method) -> raw` returns the raw
  code/token **to the caller** (for the mail) and persists **only** the
  hash-keyed record (§14.4):
  - `code`: `f"{secrets.randbelow(1_000_000):06d}"`, lookup =
    `sha256(f"{email}:{code}")` — scoped to the email.
  - `link`: `token = secrets.token_urlsafe(32)`, lookup = `sha256(token)`.
  `verify_challenge(...)` checks `purpose`, `method`, expiry and `consumed_at`;
  for `code` it increments `attempts` and **burns** the challenge once past
  `AUTH_MAX_CODE_ATTEMPTS`; on success marks `consumed_at` atomically. TTL comes
  from `SIGNUP_TTL_S` / `SIGNIN_TTL_S` by purpose.
- **Sessions.** `create_session(email) -> raw_cookie` (record under
  `sha256(cookie)`), `load_session(cookie)`, `delete_session(cookie)`; sliding
  `last_seen_at` refresh and re-issue past half-life (§14.7).
- Every write atomic (tempfile in the same dir + `os.replace`); every read
  tolerates a missing file as "not found" (§14.3).
- **In-process rate limiter** — at most `AUTH_MAX_SENDS_PER_HOUR` challenges per
  address plus a per-IP ceiling (§14.9). A module-level dict of timestamps is
  adequate for the single-container deployment; note the multi-replica caveat in
  a comment rather than solving it.

**Config additions to `src/config.py`** (the auth rows of §14.10 — **not**
`AUTH_ENABLED`/`SINGLE_USER_EMAIL`, those are 7.c):

| Variable | Default |
|---|---|
| `AUTH_VERIFY_METHOD` | `code` (`code` \| `link`) |
| `VERIFY_CODE_LENGTH` | `6` |
| `AUTH_MAX_CODE_ATTEMPTS` | `5` |
| `PUBLIC_BASE_URL` | `http://localhost:8000` (never derived from `Host`) |
| `SESSION_COOKIE_NAME` | `rb_session` |
| `SESSION_COOKIE_SECURE` | `true` |
| `SESSION_TTL_S` | `1209600` (14 d, sliding) |
| `SIGNUP_TTL_S` | `1800` (30 min) |
| `SIGNIN_TTL_S` | `900` (15 min) |
| `AUTH_MAX_SENDS_PER_HOUR` | `5` |

**New file `src/api/deps.py`** — minimal for 7.b: `current_user(request) -> User`
reads the `SESSION_COOKIE_NAME` cookie, loads the session and its user, refreshes
`last_seen_at`, and raises `401` on a missing/expired session. Only `/auth/me`
and `/auth/signout` depend on it now; the **business-route** wiring is 7.d.

**New file `src/api/auth_routes.py`** — a second `APIRouter` (unauthenticated by
default) wired into `create_app()` in `src/api/main.py` next to the existing
`router`. Routes per §14.5 / §14.13:

- `POST /auth/signup` `{first_name, last_name, email}` — `O_EXCL` claim →
  three branches (free / exists-unverified / exists-verified), each mints + mails
  the right challenge and returns an **identical** `202
  {"status":"sent","method":<code|link>}`. Method chosen by `AUTH_VERIFY_METHOD`;
  for `link`, build `{PUBLIC_BASE_URL}/#/verify?token=…` (fragment — §14.6).
- `POST /auth/signin` `{email}` — three branches; the **unverified branch mints
  a `purpose=signup` challenge, never `signin`** (R6, §14.5). All three return
  the identical `202`. Unknown-address branch mails "no account here, sign up".
- `POST /auth/verify` — body `{email, code}` (code mode) or `{token}` (link
  mode). Look up, check purpose/method/expiry/attempts; **re-check
  `email_verified` before honouring a `signin` challenge** (belt for R6, §14.5).
  On a `signup` proof: flip `email_verified`/`verified_at`. Create the session,
  `Set-Cookie` `rb_session` with `HttpOnly`, `SameSite=Lax`,
  `Secure=SESSION_COOKIE_SECURE`, `Path=/`, `Max-Age=SESSION_TTL_S` (§14.7).
  Return `200 {user}`. Errors: `400` unknown/wrong-purpose/wrong-method; `410`
  expired / consumed / attempts-exhausted (§14.13).
- `GET /auth/me` — `Depends(current_user)` → `200 UserPublic` / `401`.
- `POST /auth/signout` — `Depends(current_user)`, delete the session record,
  clear the cookie, `204`.
- **Mail-send failure → `502`** ("could not send the email, try again"); the
  minted challenge stays valid, a retry mints another (§14.9). Unsafe-method
  `Origin` check against `PUBLIC_BASE_URL` as a cheap second gate (§14.7).

**Tests** (mailer mocked via `monkeypatch.setattr(auth_routes, "send", …)`; the
`data_dir` fixture roots `DATA_DIR`; `TestClient(create_app())` as in
`test_api.py`). The §14.14 rows in scope for 7.b:

- `tests/unit/test_auth_store.py` — challenge lifecycle: expired → not honoured;
  consumed rejected on second use; `signup` proof rejected on the sign-in path
  and vice versa; `code` presented through the link path (and vice versa)
  rejected; unknown/tampered code/token rejected; **neither the raw code nor the
  raw token ever appears anywhere under `data/auth/`**. Code method: wrong code
  increments `attempts`, burns after `AUTH_MAX_CODE_ATTEMPTS` so the right code
  no longer works; one address's `sha256(email:code)` cannot verify another's;
  the per-address send cap holds. Sessions: create/load/delete, expiry, sliding
  refresh.
- `tests/unit/test_auth_routes.py` — sign-up: a second sign-up for a **verified**
  address makes no second account, same `202`, mails "you already have an
  account"; a second for an **unverified** address re-sends a fresh signup
  challenge; verifying flips `email_verified` and returns `200` + cookie.
  Sign-in / **R6**: unknown address → `202` + "no account" mail; an
  **unverified** account → same `202` but is minted a *signup* challenge, and
  **no sequence of sign-in + verify yields a session** until sign-up completes;
  a verified account signs in normally; `verify` refuses a hand-crafted `signin`
  challenge whose account is unverified. Cookie flags (`HttpOnly`, `SameSite`,
  `Secure`, `Max-Age`); `410` on expired/consumed; sign-out revokes; a
  mail-send failure surfaces as `502`.

**Docs to update:** `API-REFERENCE.md` — the `/auth/*` table (§14.13);
`TECHNICAL-DESIGN.md` §14 — mark 7.a/7.b implemented and record the two
deviations above; `OPERATIONS.md` — the auth env-var rows and the outbox note;
`PRODUCT-GUIDE.md` — the sign-up/sign-in flow now exists (single-user data
sharing still applies until 7.c–7.d); `HISTORY.md` — one entry per change,
newest first.

### Sequencing within 7.a + 7.b

7.a first (mailer is the dependency of every auth test), then 7.b. Suggested
commit split: (1) 7.a — mailer + mail config + `test_mailer.py` + docs; (2) 7.b
— schemas + `email-validator` + `auth_store.py` + `deps.py` + `auth_routes.py` +
auth config + both test files + docs.

### 7.c — per-user roots: `config.user_root` + store signatures + migration — **implemented 2026-07-23**

Move every run's output under a per-account root **without** changing what the
stores write or turning enforcement on. This is the step §14.15 insists comes
before 7.d: "moving the data while every route is still reachable makes the
migration verifiable on its own." Develop and test 7.c with **`AUTH_ENABLED=false`**
so `current_user` yields the single-user synthetic account and the business
routes stay open (§14.11); 7.d is what makes the shipped `AUTH_ENABLED=true`
default fail-closed.

**Config additions to `src/config.py`** — the two rows §14.10 deferred out of 7.b
(they only matter once the stores take a user), following the existing
bool-parsing idiom:

| Variable | Default | Purpose |
|---|---|---|
| `AUTH_ENABLED` | `true` | `false` runs legacy single-user mode (§14.11) |
| `SINGLE_USER_EMAIL` | `local@localhost` | The account used when auth is off; its `uid` roots the legacy data |

**`config.user_root(email) -> Path`** — the single place `DATA_DIR/"users"/uid`
is spelled (§14.8). Normalize the email, compute `uid = sha256(normalize(email))`
(reuse `auth_store.normalize`/`auth_store.uid` — do **not** duplicate the hash),
assert `uid` against `^[0-9a-f]{64}$` (belt-and-braces; a hash always matches),
and return the path. Add a module-level `_within(root, path) -> bool`
(`Path.resolve()` + `is_relative_to`) that each store asserts before opening
anything — defense in depth against a malformed id inside one user's own tree
(§14.2, §14.8).

**Store signatures gain the user (email) as the first positional argument**
(§14.8) — required, never defaulted, so every existing call site is a **type
error until updated** and no missed site can silently write the shared tree:

- `profile_store` — `_profiles_dir()` → derives from `config.user_root(email)`;
  `save_profile(email, profile, profile_id=None)`, `load_profile(email,
  profile_id, version=None)`, `latest_version(email, ...)`, `list_versions(email,
  ...)`, `_profile_dir(email, profile_id)`.
- `run_store` — `_sources_root`/`_output_root` derive from `user_root(email)`;
  `sources_dir(email, run_id)`, `output_dir(email, run_id)`,
  `save_source_file(email, run_id, ...)`, `add_source_entry(email, run_id, ...)`,
  `write_manifest(email, run_id, ...)`, `load_manifest(email, run_id)`,
  `link_profile(email, run_id, ...)`, `save_output(email, run_id, ...)`. The pure
  helpers that touch no root (`source_entry`, `prune_source_document`,
  `_free_path`) are unchanged.
- `document_store` — `document_dir(email, tailor_id)`, `document_path(email,
  tailor_id, ...)`, `find_document(email, ...)`, `list_documents(email, ...)`,
  `save_result`/`load_result`/`save_review`/`load_review(email, tailor_id, ...)`.
  `validate_tailor_id` stays as in-tree defense in depth (§14.2).

**Call-site updates.** Each business handler in `src/api/routes.py` obtains the
email from `current_user` and threads it into the stores. In 7.c `current_user`
(`src/api/deps.py`) gains its **`AUTH_ENABLED=false` branch**: return a synthetic
verified `User(email=SINGLE_USER_EMAIL, email_verified=True)` instead of reading a
cookie (§14.11), so with auth off no login is needed and the routes are still
open. The `Depends(current_user)`/router-level enforcement that 401s a missing
cookie is **7.d**. The graph-invocation code paths (ingestion/tailoring) that
call the stores also take the email through.

**Migration script `scripts/migrate_to_users.py`** (§14.11) —
`--email you@example.com`: create the account record (verified), compute `uid =
sha256(normalize(email))`, then `os.replace` each of
`data/{profiles,sources,output,documents}` into `data/users/{uid}/`. A rename
within one filesystem, so it is instant and reversible; nothing is copied or
rewritten because the per-user tree is byte-for-byte the §13 schema (§14.3).
**Idempotent**, **refuses to run if the target root is non-empty**, and prints
the `email → uid` mapping.

**Tests — `tests/unit/test_user_root.py` + `tests/unit/test_migration.py`** (the
§14.14 "Migration" row + the storage-rooting mechanics; the full R3 isolation
suite is **7.d**):

- `config.user_root` returns `DATA_DIR/users/{sha256(email)}`; normalization means
  `A@X.com` and `a@x.com` resolve to one root; the returned `uid` matches
  `^[0-9a-f]{64}$`; `_within` rejects a `..`-joined path.
- The stores round-trip a profile / run / document under a given email and **the
  bytes land under `data/users/{uid}/`**, nothing at the legacy top level.
- `AUTH_ENABLED=false`: `current_user` returns the `SINGLE_USER_EMAIL` account and
  a full save/load goes through `user_root(SINGLE_USER_EMAIL)` — the single code
  path §14.11 requires (auth-off must not be the untested branch).
- Migration moves a populated legacy tree into the right `uid`, is idempotent on a
  second run, refuses a non-empty target, and the pre/post reads match.

**Docs to update:** `TECHNICAL-DESIGN.md` §14 (mark 7.c implemented; storage now
per-user, business routes still open until 7.d); `OPERATIONS.md` (`AUTH_ENABLED`
/ `SINGLE_USER_EMAIL` rows + the `migrate_to_users.py` runbook); `API-REFERENCE.md`
("no API surface change — storage rooting + migration only"); `PRODUCT-GUIDE.md`
(data is now per-account on disk, though sharing persists until 7.d enforces);
`HISTORY.md` (one entry per change).

### 7.d — enforcement flip + the non-path isolation fixes + R3 suite — **implemented 2026-07-23**

Turn the guarantee on. After 7.c the data is already rooted per account; 7.d has
"exactly one thing to prove" (§14.15) — that no request can reach another user's
root, by any parameter or side channel.

**Fail-closed `current_user`.** With `AUTH_ENABLED=true` (the shipped default),
`current_user` reads the `SESSION_COOKIE_NAME` cookie, loads the session + user,
refreshes `last_seen_at`, and **raises `401` on a missing/expired session**
(§14.8) — the branch already written in 7.b, now actually guarding business
routes. The `AUTH_ENABLED=false` synthetic-account branch from 7.c is retained
for legacy/integration mode.

**Router-level dependency (§14.8).** Move the existing business routes off the
bare `router = APIRouter()` onto `APIRouter(dependencies=[Depends(current_user)])`,
so **a route added later is protected unless someone opts it out** — the opposite
failure mode from decorating each handler. `/healthz` and `/auth/*` stay on a
second, unauthenticated router. Handlers read the email from the resolved
dependency rather than each re-declaring it.

**`404`, never `403`, for an id under another root** (§14.8): a `403` confirms the
id is real and makes the endpoint an enumeration oracle. An id that fails
`_within` or does not exist under the caller's root returns the same `404` whether
it never existed or belongs to someone else.

**Three isolation fixes that are *not* a filesystem path** (§14.8) — a
storage-only change would miss all three:

1. **SSE job registry** (`JobRegistry`/`jobs` in `src/api/routes.py`, an
   in-process `dict[job_id, Queue]`). Today any signed-in user can subscribe to
   another's ingest and watch node-by-node progress. Give each registry entry an
   **owner** (`uid`) and have `GET /ingest/{job_id}/events` return `404` for
   anyone else. Set the owner when the job is created in `POST /ingest`.
2. **Tailoring checkpointer `thread_id`** — `src/api/routes.py:324` returns
   `{"configurable": {"thread_id": tailor_id}}`, so a guessed `tailor_id` could
   resume someone else's paused human-review run. Namespace it to
   `f"{uid}:{tailor_id}"` everywhere the config is built (the review/resume paths
   must agree on the same namespaced key).
3. **Logs** — `set_run_id` (`src/utils/logging_setup.py`) gains a companion
   `set_user` that records the **`uid`** (the `sha256(email)` handle), **not** the
   address: the user-id is now PII, so attribution uses the pseudonymous hash.
   Codes, link tokens, session cookies and raw emails are never logged; wire
   `set_user` in the ingest/tailor entry points alongside `set_run_id`.

**Tests — the R3 isolation suite in `tests/unit/test_isolation.py`** (§14.14),
plus session enforcement rows folded into `test_auth_routes.py`:

- **Cross-user `404`.** With two accounts and a fixture profile/tailor in each,
  as A: `GET /profile/{B_id}`, `PUT /profile` targeting B's id,
  `GET /document/{B_tailor}`, `GET /tailor/{B}/review`, `POST /tailor/{B}/resume`,
  and `GET /ingest/{B_job}/events` all return `404` — never `403`, never B's data.
- **Traversal.** Ids containing `../`, absolute paths and URL-encoded separators
  are rejected before touching disk.
- **Nothing escapes the root.** After a full ingest+tailor as A, nothing exists
  outside `data/users/{A_uid}/`.
- **Unauthenticated → `401` on every business route**, parametrized over the
  router's route table so a **newly added unprotected route fails the suite**;
  expired session → `401`; sign-out revokes.
- **SSE owner** — B subscribing to A's `job_id` gets `404`; A gets the stream.
- **`thread_id` namespacing** — a paused review run for A cannot be resumed under
  B's session even with the correct `tailor_id`.
- **Logs** carry the `uid`, never the raw email, and never a code/token/cookie.

**Docs to update:** `TECHNICAL-DESIGN.md` §14 (mark 7.d implemented; enforcement
is now on, the three non-path fixes described); `API-REFERENCE.md` (every business
route now requires a session → `401`; ids resolve under the session's root only,
cross-user → `404`); `PRODUCT-GUIDE.md` (accounts are now isolated end to end);
`OPERATIONS.md` (only if the enforcement flip changes a runbook — otherwise the
one-line "no operational change" note); `HISTORY.md` (one entry per change).

### 7.e — frontend: `AuthGate` + sign-up/in/verify panels + `api.ts` `401` — **implemented 2026-07-23**

The React layer that puts the three screens in front of the app and makes a
mid-session expiry surface as sign-in rather than a wall of failed panels (§14.12).
Backend is untouched.

**New components under `frontend/src/`** (§14.12):

- **`AuthGate`** wraps `App`. `GET /auth/me` via TanStack Query: `401` → render
  the auth screens; success → the existing panels plus the user's name and a
  **Sign out** button in the header.
- **`SignUpPanel`** — first name, last name, email → `POST /auth/signup` →
  advance to `VerifyPanel` in **code** mode (remember the email so the code can
  be posted with it), or a "check your inbox" message in **link** mode. Validate
  the three fields client-side.
- **`SignInPanel`** — email → `POST /auth/signin` → same handoff. **Identical
  confirmation copy in every branch**, so the screen leaks no more than the
  uniform-`202` API does.
- **`VerifyPanel`** — **code mode:** a 6-digit input, `POST /auth/verify
  {email, code}` (remembered email, no re-typing); on `410`/attempts-exhausted,
  offer "send me a new code". **link mode:** rendered when the hash route is
  `#/verify` — read `token`, call `history.replaceState` to clear the fragment
  (§14.6), `POST /auth/verify {token}`, offer "send me a new link" on `410`.
  Either way, success hands off to the app.

**`lib/api.ts`** — send `credentials: "same-origin"` on every call, and add one
rule: a `401` from any call **clears the query cache and drops to `AuthGate`'s
signed-out state** (§14.12). This must compose with the Phase 6.c rule that a
*failed refresh* must not erase loaded data — a `401` is exactly the case where
erasing is correct, distinguished from a network failure **by status, not by
guesswork**.

**Sign out** reuses Phase 6.a's remount: `POST /auth/signout`, then bump
`sessionKey` and `queryClient.clear()` — the same mechanism "Clear everything"
uses, so no stale panel outlives the identity it was rendered for (§14.12).

**Tests (vitest + Testing Library)** — `testUtils.tsx` gains a **default
`GET /auth/me` stub** so the existing panel suites keep testing what they were
written for now that they sit behind the gate (§14.12, §14.14). New cases:

- Signed-out (`/auth/me` → `401`) renders the auth screen and **no** panels.
- Sign-up validates its three fields before posting.
- **Code mode:** the verify screen posts `{email, code}` with the remembered
  email and shows "send me a new code" on `410`.
- **Link mode:** on `#/verify` it posts the token from the hash and clears the
  fragment.
- A **mid-session `401`** drops to sign-in, while a **network** failure still
  keeps the loaded profile on screen (the Phase 6.c behaviour must survive).

**Docs to update:** `PRODUCT-GUIDE.md` (the sign-up/sign-in/verify user flow, the
sign-out behaviour, session expiry); `TECHNICAL-DESIGN.md` §14/§10 (the
`AuthGate` boundary and the `api.ts` `401`-vs-network split); `OPERATIONS.md`
(only if the panels need a build/env note — otherwise the "no operational change"
line); `API-REFERENCE.md` ("no API change — frontend only"); `HISTORY.md` (one
entry per change).

### Sequencing within 7.c–7.e

The build order is **7.c → 7.d → 7.e** and the ordering matters (§14.15): 7.c
moves the data and threads the email through the stores while every route is
still reachable (verifiable in isolation via the migration + auth-off tests);
7.d then has **one thing to prove** — that the flip to fail-closed plus the three
non-path fixes actually isolate accounts (the R3 suite); 7.e is purely the
frontend and depends on 7.d's `/auth/*` enforcement being real. Suggested commit
split, one per step: (7.c) config + `user_root` + store signatures + call sites +
`migrate_to_users.py` + `test_user_root.py`/`test_migration.py` + docs; (7.d)
fail-closed `current_user` + router dependency + SSE-owner + `thread_id` +
`set_user` + `test_isolation.py` + docs; (7.e) `AuthGate` + three panels +
`api.ts` + `testUtils.tsx` + vitest + docs.

---

## Phase 8 — Profile picker + larger fonts — **implemented 2026-07-23**

Two small user-requested UI features. Neither changes the pipeline, the
anti-fabrication guarantees, or per-account isolation.

### 8.a — "Load an existing profile" becomes a dropdown of the user's profiles

**Problem.** The header loader (`frontend/src/App.tsx`) was a free-text `<input>`
into which the user had to type an exact `profile_id` (a 12-char hex like
`a1b2c3d4e5f6`). Nothing enumerated a user's profiles: `profile_store` only had
`list_versions(email, profile_id)` for one *known* id, so a dropdown could not be
built from the API as it stood.

- **Backend — `profile_store.list_profiles(email) -> list[dict]`.** Globs the
  directories under the per-user `_profiles_dir(email)`, and for each reads its
  `latest_version` and loads that one version to derive a label
  (`profile.name` → `profile.headline` → the id) plus the `latest` pointer's
  mtime. Newest-first. A profile whose latest version can't be read still appears,
  labelled by its id (never silently dropped). Cost is one small read per profile,
  not per version.
- **Backend — `GET /profiles`** (Depends `current_user`) returns
  `{"profiles": [{"profile_id", "latest_version", "label", "updated"}]}`, scoped
  to the caller's own root exactly like `GET /profile/{id}` — another account's
  ids never appear. Placed above `GET /profile/{profile_id}` so the static path
  isn't captured by the `{profile_id}` route.
- **Frontend.** `listProfiles()` in `lib/api.ts` + `ProfileSummary` /
  `ProfileListResponse` in `lib/types.ts`. `App` replaces the `<input>` with a
  TanStack-Query-backed `<select>` (query key `["profiles"]`): option text is
  `label — id` (or just the label when it equals the id), with a disabled
  placeholder that reads "No profiles yet" when empty else "Select a profile…".
  A new `activateProfile(id)` (used by both the picker's *Load* and
  `SourcesPanel.onIngested`) sets the active id **and** invalidates
  `["profiles"]`, so a freshly built profile shows up in the list without a manual
  refresh. **Decision:** the free-text box is fully replaced (the dropdown covers
  the real use); no manual-id fallback was kept.

**Tests:** `test_profile_store.py` (empty for a new account; label from name;
id-fallback on a blank name; another account's profile excluded);
`test_api.py::test_list_profiles_returns_the_callers_profiles`;
`App.test.tsx` (dropdown lists the user's profiles; select + Load activates one;
the existing session-lifecycle tests updated to select rather than type).

### 8.b — Larger fonts (moderate bump)

Pure CSS in `frontend/src/styles.css`. `body` gains `font-size: 17px`; the app
title (`.app > header h1`) 1.2 → 1.6rem; panel headers (`.panel h2`) 1 → 1.25rem;
the edit boxes (`input`/`textarea`, now also `input[type="password"]` and
`select`) gain `font-size: 1.05rem` and `padding: 0.45rem`. No behavioural change,
so no test asserts pixel sizes; verified by `npm run build` and visually.

---

## Phase 9 — Load, review and edit the GitHub source before "Build profile" — **implemented 2026-07-25**

### Goal

Today a GitHub username is fetched *inside* `POST /ingest`: the assembled
document goes straight into the extraction LLM, and the user first sees what
GitHub actually returned only afterwards — as projects in the profile, or as
skipped repos in the warning list. Phase 9 splits the fetch out of the ingest
run so the user can look at the document, correct it, and only then build:

1. **Load GitHub** — a new button beside the GitHub fields fetches the data and
   archives it, without running the graph.
2. The archived `github.json` is returned to the browser.
3. It opens in a **view/edit window** (a textarea over the document's
   `raw_text`).
4. **Discard** drops the unsaved edits, **Save** persists them to the archived
   `github.json`; either way the window closes.
5. **Build profile** then ingests the *staged* document — it never refetches, so
   the edits are exactly what the extractor sees.

### Why edit the raw document rather than the profile afterwards

The profile editor (Phase 4/6) can already fix a wrong bullet, but by then the
LLM has read the noise: an archived repo, a fork someone else wrote, a README
that describes a template, a private repo the user does not want considered. The
cheapest place to remove those is before extraction, and the assembled document
is already the artifact the run archives (`sources/{run_id}/github/github.json`),
so editing it needs no new storage concept — only a staged run.

### Decisions

- **The staged run id is the ingest run id.** `Load GitHub` mints the `ui-…` id
  that `SourcesPanel` currently mints at submit time, and `Build profile` reuses
  it as both `job_id` and `run_id`. One run directory therefore holds the GitHub
  document, the CVs uploaded afterwards, one `manifest.json` and `output.json` —
  no cross-run references, and the SSE subscribe-before-POST pattern is unchanged.
  Re-clicking `Load GitHub` mints a fresh id and orphans the previous directory
  (harmless: it is an audit copy with a manifest and no linked profile).
- **Only `raw_text` is editable.** `PUT` takes `{raw_text}` and rewrites that one
  field of the stored `SourceDocument`; `id`, `source_type` and `stored_path`
  stay server-owned, so an edit can never re-label a GitHub document as a CV or
  point extraction at another file.
- **The as-fetched copy is kept, write-once.** The first edit copies the fetched
  document to `github.raw.json` before overwriting `github.json` — the same
  sidecar `run_store.prune_source_document` already uses for extraction pruning.
  That sidecar becomes **write-once**: today it is rewritten unconditionally, so
  an edited-then-pruned run would leave the "as-fetched" file holding the
  *edited* text and lose the provider's real answer. Whoever wrote it first
  (edit or prune) wrote the as-fetched copy; later writers must not clobber it.
- **Staged ⇒ no refetch.** With `use_staged_github` set, `github_username` is a
  display value only: `/ingest` reads the archived file and never calls the
  GitHub API, so the token is not needed and is not sent.
- **Discard means "drop my unsaved edits"**, not "unload GitHub". Unloading is a
  separate *Remove* control on the staged summary line, and it clears client
  state only — the archived copy stays for provenance.

### 9.a — Backend: stage, edit and consume the GitHub source — **implemented 2026-07-25**

**`POST /github/load`** (`src/api/routes.py`, business router, so
`Depends(current_user)` already applies). Form fields `github_username`
(required), `github_token` (optional, same per-request semantics and same
never-persisted/never-logged rule as `/ingest`), `job_id` (optional; the client
supplies the `ui-…` id it will ingest under).

Body: `fetch_github_profile` on a worker thread (`anyio.to_thread.run_sync`, as
`/ingest` does) → `run_store.save_source_file(email, run_id, "github",
"github.json", …)` → `run_store.write_manifest` with that single entry
(`profile_id`/`version` still `null`). Returns:

```json
{"run_id": "...", "source_id": "github:octocat", "username": "octocat",
 "raw_text": "...", "size_bytes": 12345, "repo_count": 17}
```

`repo_count` is `len(split_repo_sections(raw_text)[1])` — the existing splitter
in `src/tools/github_client.py`, reused rather than a new regex.

**`PUT /github/{run_id}`** — JSON `{"raw_text": "..."}`.
- `run_id` is validated by `run_store.sources_dir` (its `config.within` check),
  whose `ValueError` becomes a `400`; a traversal id therefore never resolves.
- Missing `sources/{run_id}/github/github.json` → `404`. Because the path is
  built from the caller's own root, another account's run is a `404` here too —
  the same "does not exist for you" answer as `/profile/{id}` (§14.8).
- Empty/whitespace `raw_text` → `400` ("an empty GitHub document has nothing to
  extract" — the ingest graph would reject it later anyway, at much greater
  cost). A size ceiling (1 MiB) rejects a pathological paste with `400`.
- Writes via a new `run_store.save_edited_source_document(path, raw_text)`,
  which preserves `<stem>.raw.json` **only when it does not already exist**, then
  rewrites `raw_text` in the JSON. `prune_source_document` is changed to share
  that write-once sidecar rule (see Decisions).
- Refreshes the manifest entry's `size_bytes`/`sha256` in place via a new
  `run_store.update_source_entry(email, run_id, source_id, entry)` (a manifest
  whose checksum no longer matches the file it describes is worse than none).
- Returns `{"run_id": ..., "size_bytes": ..., "sha256": ..., "repo_count": ...}`.

**`POST /ingest`** gains `use_staged_github: bool = Form(False)`. When set, the
existing `if github_username:` branch is replaced (for that request) by a read of
`sources/{run_id}/github/github.json`: the JSON is parsed back into a
`SourceDocument`, its `stored_path` is set to that path (so the pruning pass in
`store_profile` keeps working), and it joins `sources` + `manifest_entries`
exactly as a freshly fetched document does. A missing staged file → `400`
("no staged GitHub data for run …" — silently ingesting *without* GitHub after
the user curated it is the failure mode worth being loud about). The `job_id`
the client sends is the staged run id, so no second run directory appears.

**Files:** `src/api/routes.py`, `src/utils/run_store.py`; no schema change
(`SourceDocument` already carries `stored_path`), no new env var.

### 9.b — Frontend: the "Load GitHub" button and the edit window — **implemented 2026-07-25**

- **`frontend/src/lib/api.ts`** — `loadGithub({username, token, jobId})` (POST,
  `FormData`, token sent only when non-blank) and `saveGithubSource(runId,
  rawText)` (PUT, JSON). `IngestInput` gains `useStagedGithub: boolean`, sent as
  the `use_staged_github` form field; the GitHub token is omitted when staged.
- **`frontend/src/lib/types.ts`** — `GitHubSource` (`run_id`, `source_id`,
  `username`, `raw_text`, `size_bytes`, `repo_count`) and the PUT response.
- **`frontend/src/panels/GitHubSourceEditor.tsx`** (new) — the window: a
  `<section role="dialog" aria-label="GitHub data">` holding a monospace
  `<textarea>` (label "GitHub data (editable)"), a "N repositories · X KB" line,
  and **Save changes** / **Discard** buttons. Save runs the PUT mutation and
  closes on success; a failed save **keeps the window open** with a `role="alert"`
  message, because closing it would destroy the user's edit. Discard resets the
  draft to the last saved text and closes without a request.
- **`frontend/src/panels/SourcesPanel.tsx`** —
  - a **Load GitHub** button under the token field, disabled while the username
    is blank or a load is in flight ("Loading…"); a failed load shows
    `role="alert"` and stages nothing.
  - staged state `{runId, username, rawText, repoCount, sizeBytes}` plus an
    `editorOpen` flag. When staged and closed, a summary line renders
    "GitHub data loaded for **octocat** — 17 repositories" with **View / edit**
    and **Remove** (client-state only).
  - `nothingToSend` is satisfied by staged GitHub as well as by a typed username.
  - **Build profile** is disabled while the editor is open, with the hint "Save
    or discard the GitHub data first" — the linear order the user asked for
    (load → review → close → build), and it removes the ambiguity of ingesting
    text that is on screen but not yet saved.
  - `mutation.mutationFn` uses `staged.runId` as the `jobId` and sets
    `useStagedGithub` when staged; otherwise today's behaviour is unchanged, so
    a user who ignores the new button keeps the one-click flow.
  - `onSuccess` clears the staged GitHub state along with the files, so the next
    build mints a fresh run id rather than writing into the completed run.
- **`frontend/src/styles.css`** — `.dialog` / `.code-edit` (monospace, ~18 rows,
  `resize: vertical`) styling only.
- **`frontend/src/panels/TutorialPage.tsx`** — the step-1 paragraph ("Click
  *Build profile* …") gains the optional Load-GitHub-then-review step; the token
  section stays as is.

### Sequencing

9.a first (endpoints + `run_store` helpers + their unit tests), then 9.b against
the real endpoints. The two are independently mergeable: until 9.b ships, the
staging endpoints are simply unused and `/ingest` behaves exactly as today.

### Tests

**Backend** — new `tests/unit/test_github_staging.py` (`fetch_github_profile`
monkeypatched in `src.api.routes`, no network):
- `POST /github/load` archives `sources/{run_id}/github/github.json`, writes a
  manifest with one entry, and returns `raw_text` + a `repo_count` matching the
  `### Repository:` sections.
- `PUT` rewrites `raw_text`, creates `github.raw.json` with the as-fetched text,
  and a **second** `PUT` leaves that sidecar untouched (write-once).
- `PUT` updates the manifest entry's `sha256`/`size_bytes`.
- `PUT` rejects empty text (`400`), an over-size body (`400`), a traversal
  `run_id` (`400`), an unknown run (`404`), and another account's run (`404`).
- `/ingest` with `use_staged_github=true` extracts the **edited** text and never
  calls `fetch_github_profile` (asserted via a monkeypatched spy that fails the
  test if called); with no staged file it returns `400`.
- `tests/unit/test_run_store.py` — `prune_source_document` no longer overwrites
  an existing `.raw.json` (the write-once change), and the existing
  first-prune-creates-it assertion still holds.
- `tests/unit/test_isolation.py` — one case: account B cannot `PUT` account A's
  staged run.

**Frontend** — `frontend/src/__tests__/SourcesPanel.test.tsx` (extended):
- "Load GitHub" with a username opens the editor showing the returned text; with
  a blank username the button is disabled.
- editing + **Save changes** calls `saveGithubSource` with the edited text and
  closes the window; a failed save keeps it open and shows the error.
- **Discard** closes without calling the API and keeps the last saved text.
- **Build profile** is disabled while the editor is open, and once closed calls
  `ingest` with `jobId` = the staged run id and `useStagedGithub: true`, with no
  GitHub token.
- a run with no staged GitHub still posts `useStagedGithub: false` and the typed
  username (no regression to the existing flow).

### Docs to update (mandatory per CLAUDE.md)

- `API-REFERENCE.md` — `POST /github/load`, `PUT /github/{run_id}`, and the new
  `use_staged_github` field on `POST /ingest` (with the "staged ⇒ no refetch,
  no token" note).
- `TECHNICAL-DESIGN.md` — §13 implementation note for Phase 9 and an updated
  ingestion data-flow diagram showing the staged GitHub document entering
  `ingest_sources` from the run archive; the write-once `.raw.json` rule.
- `PRODUCT-GUIDE.md` — the sources flow gains the load → review → save → build
  step, and the "what the extractor sees" guarantee.
- `OPERATIONS.md` — one-line note: no new env vars or dependencies in Phase 9.
- `HISTORY.md` — one entry per merged step (9.a, 9.b), newest first.

### Verification (end of Phase 9)

Browser flow against a real account: type a GitHub username → **Load GitHub** →
the window shows the assembled document → delete one `### Repository:` section →
**Save changes** → the window closes and the summary line shows the new size →
**Build profile** → the resulting profile contains no project from the deleted
repo, `data/users/{uid}/sources/{run_id}/github/github.json` holds the edited
text, `github.raw.json` still holds the full as-fetched document, and
`manifest.json` + `output.json` for that same `run_id` describe the run. Repeat
with **Discard** and confirm the previously saved text survives and no `PUT` is
issued (network tab). Confirm the token appears in no log line and in no file
under `data/`.

---

## Phase 10 — Repository depth: declared technologies, scale and complexity — **implemented 2026-07-25**

### Goal

A GitHub repository today renders as description + primary language +
`/languages` keys + stars + a README excerpt (`_render_repo` in
`src/tools/github_client.py`). That is enough to *name* a project and nowhere
near enough to *match it against a job description*. Three classes of fact are
missing, and all three are the ones a JD is actually written in:

1. **The technologies the repo really uses.** GitHub's `/languages` reports
   *languages* (Python, C++), never *stacks*. A LangGraph agent service and a
   Django CMS are both "Python, 100%". The stack is declared, literally, in
   files the repo already contains — `requirements.txt`, `pyproject.toml`,
   `package.json`, `pom.xml`, `go.mod`, `CMakeLists.txt`, `Makefile` — and a JD
   asking for "LangChain", "agentic", "FastAPI" or "deep learning" can only be
   matched from those.
2. **Size.** "Built a service" reads very differently from "built a 40-file
   prototype" and from "built a 200k-line platform", and nothing in the current
   document distinguishes them.
3. **Complexity.** Multi-language, containerised, CI-gated, multi-contributor,
   long-lived work is the evidence behind every "production experience" and
   "large-scale systems" line in a senior JD.

Phase 10 collects these three, plus a short list of cheap high-value extras
(§10.e), and renders them as *labelled facts with their evidence attached* so
the anti-fabrication chain stays honest.

### Why this belongs in the source document, not in the tailoring prompt

Everything downstream is text: `skills/source-extraction/SKILL.md` instructs the
extractor to take only what is **literally present** in the document. So a fact
that is not written into `raw_text` cannot reach `CareerProfile`, and therefore
cannot reach the tailored CV — no prompt change can recover it. Conversely,
anything written into `raw_text` *becomes* a fact to the extractor. This cuts
both ways and drives the central rule of this phase:

> **Every derived or estimated value is rendered with the evidence that produced
> it and with its uncertainty stated in the line itself.** A domain label never
> appears without the dependencies that implied it; an estimated line count
> never appears without the word "estimated".

Without that rule the phase would manufacture exactly the confident-but-unfounded
claims the validation gate exists to catch.

### Why it lands after Phase 9

Phase 9 stages the assembled GitHub document for human review *before* the
extraction LLM reads it. The enriched document is bigger and more inferential
than today's, so having a human able to trim it before spending extraction
tokens is a precondition, not a nice-to-have.

### Decisions

- **One recursive tree call is the primitive.**
  `GET /repos/{full}/git/trees/{default_branch}?recursive=1` returns, in a
  *single* request, every path in the repo with per-blob byte sizes and blob
  SHAs. From that one response come: which manifest files exist (so blobs are
  fetched only for files that are actually there), the source-file count, total
  bytes, directory count, maximum path depth, test-file count, and the presence
  of CI / container / IaC / build files. Any alternative (probing
  `/contents/{path}` per candidate manifest) costs one call per guess and
  returns less.
- **Analysis is for owned and organization repos only — never the external
  tier.** A stack profile describes *the project*; for a repo the user does not
  own, the project is someone else's and the user's contribution is the N merged
  PRs already rendered. Adding a tech profile there would hand the extractor
  material to mis-attribute, which is the failure mode Phase 1.f/1.g exists to
  prevent. `_render_external` is untouched by this phase.
- **Line counts are estimates by default, and say so.** Exact LOC requires the
  source. The default derives an estimate from the exact `/languages` byte
  counts (already fetched, zero extra calls) using a per-language
  bytes-per-line divisor, and the rendered line carries the word "estimated".
  An opt-in `GITHUB_LOC_MODE=exact` downloads the tarball and counts for real.
  **As built:** `GITHUB_LOC_MODE` accepts `estimate` (default) and `off` only —
  the `exact` tarball mode is *not implemented* and falls back to `estimate`,
  since a bandwidth-heavy download per repo buys precision the rendered line is
  deliberately hedged against anyway. Revisit only if a real run shows the
  estimate misleading.
- **Complexity is a deterministic band computed in Python, never an LLM
  judgement, and always rendered above its evidence.** The band exists so the
  tailoring model can compare repos at a glance; the evidence list exists so
  every claim it then writes is citable. A band alone would be an opinion the
  extractor could not source.
- **No schema change in this phase.** The declared-technology list maps
  straight onto the existing `Project.technologies` and `Skill`
  (`language|framework|domain|tool`) fields in `src/models/schemas.py`; scale
  and complexity ride in prose the extractor folds into `Project.description`.
  Structured `Project.scale` / `Project.complexity` fields were considered and
  **deferred**: they would ripple into synthesis, tailoring, the docx renderer
  and the profile-editor UI, and it is not yet known whether the tailoring model
  uses the information at all. Revisit only after a real run shows it does
  (recorded as 10.h below).
- **Degrade, never fail.** Every new call follows the existing
  `_keep_contributed` discipline: a 403/429 sets a `degraded` flag, logs a
  WARNING, and the repo falls back to today's rendering. A `truncated: true`
  tree (very large repos) does the same for that repo. GitHub ingestion must
  never fail because the enrichment failed.

### 10.a — `src/tools/tech_manifest.py` — pure, offline, fully unit-testable — **implemented 2026-07-25**

New module. **No network, no httpx import** — it takes file *contents* as
strings and returns structured results, so every parser is testable from a
fixture string.

```python
@dataclass(frozen=True)
class DeclaredTech:
    name: str          # canonical display name, e.g. "LangGraph"
    raw: str           # the dependency token as declared, e.g. "langgraph>=0.2"
    category: str      # "language" | "framework" | "domain" | "tool"
    source_file: str   # e.g. "requirements.txt"
    domains: tuple[str, ...] = ()   # e.g. ("Agentic AI", "LLM applications")

def parse_manifest(filename: str, content: str) -> list[DeclaredTech]: ...
def manifest_filenames() -> frozenset[str]:  # what 10.b looks for in the tree
```

As built, three additions to that surface:
`is_manifest(path)` — the matcher 10.b should actually call, since the
pattern families (`requirements*.txt`, `docker-compose*.y*ml`,
`.github/workflows/*.y*ml`) are paths, not fixed basenames;
`split_declared(techs) -> (mapped, unmapped)`, which partitions results for the
two rendering lines in §10.c; and `UNKNOWN` as the `category` of a dependency
with no alias-table entry. TOML is read by a small section scanner rather than
`tomllib` — that module is 3.11-only and the project venv is 3.10, and four
dependency tables do not justify a new runtime dependency.

Parsers, keyed by basename (and by `.github/workflows/*.yml` glob):

| Ecosystem | Files | Extraction |
|---|---|---|
| Python | `requirements*.txt`, `pyproject.toml`, `setup.py`, `Pipfile`, `environment.yml` | requirement lines with extras/markers/version pins stripped; PEP 621 `[project.dependencies]` + `[project.optional-dependencies]`; poetry `[tool.poetry.dependencies]`; regex over `install_requires=[...]`; conda `dependencies:` |
| JS/TS | `package.json` | `dependencies` + `devDependencies` keys |
| C/C++ | `CMakeLists.txt`, `Makefile`, `conanfile.txt`, `vcpkg.json` | `find_package(X …)`, `target_link_libraries(… X …)`; `-lfoo`, `-I/path/foo`, `pkg-config --libs foo`; conan/vcpkg requires lists |
| JVM | `pom.xml`, `build.gradle`, `build.gradle.kts` | `<artifactId>`; `implementation "group:artifact:ver"` |
| Go / Rust / Ruby / PHP | `go.mod`, `Cargo.toml`, `Gemfile`, `composer.json` | `require` blocks, `[dependencies]`, `gem "x"`, `require` object |
| Runtime / infra | `Dockerfile`, `docker-compose.yml`, `.github/workflows/*.yml` | `FROM` base images; compose service `image:` values (postgres, redis, kafka, elasticsearch); workflow `uses:` actions and deploy targets |

Parsing is best effort and **must not raise**: a malformed TOML/XML/JSON file
returns `[]` with a DEBUG log. A manifest that half-parses is better than an
ingest that dies on someone's broken `pyproject.toml`.

**The alias table** (module-level dict, the part that is expected to grow —
keep it as plain data, alphabetised, one line per entry):

```
langchain, langchain-*   -> LangChain      [framework]  domains: Agentic AI, LLM applications
langgraph                -> LangGraph      [framework]  domains: Agentic AI, LLM applications
anthropic                -> Claude API     [framework]  domains: LLM applications
openai                   -> OpenAI API     [framework]  domains: LLM applications
torch, pytorch-*         -> PyTorch        [framework]  domains: Deep Learning
tensorflow, keras        -> TensorFlow     [framework]  domains: Deep Learning
transformers             -> Hugging Face Transformers [framework] domains: Deep Learning, NLP
scikit-learn             -> scikit-learn   [framework]  domains: Machine Learning
pandas, numpy, polars    -> …              [framework]  domains: Data engineering
fastapi, uvicorn         -> FastAPI        [framework]  domains: REST APIs, Async services
django, flask            -> …              [framework]  domains: Web backends
pydantic                 -> Pydantic       [framework]
sqlalchemy, alembic      -> SQLAlchemy     [framework]  domains: Databases
chromadb, faiss, pgvector, qdrant -> …     [tool]       domains: Vector search, RAG
boto3, aws-sdk-*         -> AWS SDK        [tool]       domains: Cloud (AWS)
google-cloud-*           -> Google Cloud SDK [tool]     domains: Cloud (GCP)
kubernetes, helm         -> Kubernetes     [tool]       domains: Container orchestration
react, vue, svelte, next -> …              [framework]  domains: Frontend
pytest, vitest, junit, gtest -> …          [tool]       domains: Automated testing
eigen, opencv, boost, cuda, tbb -> …       [framework]  domains: (per entry: Numerical computing / Computer vision / GPU computing)
```

Rules for the table:
- Matching is on the **normalised** dependency name (lowercase, `_`→`-`, extras
  and version specifiers stripped), with explicit prefix wildcards only.
- A dependency with **no** table entry is **kept**, not dropped — rendered under
  "Other declared dependencies", so a niche but JD-relevant library still
  reaches the extractor as a literal declared fact.
- `domains` are the inferential part and are *only ever rendered with their
  evidence* (§10.c).

### 10.b — `src/tools/repo_analysis.py` — the networked half — **implemented 2026-07-25**

New module so `github_client.py` does not grow a second responsibility; it holds
the httpx calls and the deterministic scoring.

```python
@dataclass(frozen=True)
class RepoAnalysis:
    tech: list[DeclaredTech]
    unmapped: list[str]
    manifest_files: list[str]
    source_bytes: int
    source_files: int
    directories: int
    max_depth: int
    test_files: int
    practices: list[str]          # "GitHub Actions CI", "Docker", "Terraform", …
    estimated_lines: int | None
    language_bytes: dict[str, int]
    commit_count: int | None
    contributor_count: int | None
    user_commit_count: int | None
    releases: int | None
    complexity_band: str          # "small" | "moderate" | "substantial" | "large"
    degraded_reason: str | None   # set when analysis was cut short

def analyze_repo(client, full_name, repo, username, language_bytes) -> RepoAnalysis | None
```

Call sequence per analysed repo (all optional, each degrading independently):

1. `GET /repos/{full}/git/trees/{default_branch}?recursive=1` — **1 call**.
   On `truncated: true`, keep only what the partial tree supports and set
   `degraded_reason`.
2. For each manifest found, capped at `GITHUB_MAX_MANIFESTS_PER_REPO`
   (priority order: language manifest > Dockerfile > compose > CI workflow):
   `GET /repos/{full}/git/blobs/{sha}` (base64) → `parse_manifest`. **≤4 calls.**
3. Only when `GITHUB_ANALYZE_DEPTH=deep`:
   `GET /repos/{full}/contributors?per_page=100&anon=false` (**1 call** —
   contributor count *and* the user's own commit share, which is what separates
   "sole author" from "one of twelve") and
   `GET /repos/{full}/releases?per_page=1` reading the `Link` rel="last" page
   number for the release count (**1 call**).

Tree-derived definitions, fixed here so the implementation is unambiguous:
- **source file** — a blob whose extension is in a `SOURCE_EXTENSIONS` set;
  paths under `node_modules/`, `vendor/`, `third_party/`, `dist/`, `build/`,
  `.venv/`, `site-packages/` and any `*.min.*` are excluded as vendored.
- **test file** — path containing a `test`/`tests`/`spec` segment or a
  `test_*` / `*_test.*` / `*.spec.*` basename.
- **practices** — `.github/workflows/*` → "GitHub Actions CI"; `Dockerfile` →
  "Docker"; `docker-compose*.y*ml` → "docker-compose"; `*.tf` → "Terraform";
  `k8s/`|`*.yaml` with `kind:` under a `deploy/`|`charts/` path → "Kubernetes";
  `Makefile`/`CMakeLists.txt` → "Make"/"CMake"; `.pre-commit-config.yaml` →
  "pre-commit"; presence of test files → "Automated tests".
  **As built:** Kubernetes is detected from path convention alone (a `.y*ml`
  under a `k8s/`, `kubernetes/`, `charts/` or `helm/` segment) — the tree call
  returns paths and sizes, never contents, so testing for a `kind:` key would
  cost a blob fetch per candidate YAML, which is exactly the per-file cost this
  phase refuses to pay. `.gitlab-ci.yml`/`Jenkinsfile`/`azure-pipelines.yml`
  were added as "CI pipeline".

**Estimated line count.** `estimated_lines = Σ (language_bytes[L] / divisor[L])`
over languages **not** in an excluded set (JSON, YAML, Markdown, HTML, SVG,
Jupyter Notebook, lock files — byte counts there are data, not code, and
notebooks embed base64 outputs that inflate the figure by an order of
magnitude). Divisors: Python 30, JavaScript 30, TypeScript 32, Java 33, C++ 26,
C 25, Go 28, Rust 30, C# 33, Kotlin 32, Swift 30, Scala 32, Ruby 26, PHP 30,
Shell 25, CSS 28, default 30. Rounded to 2 significant figures before
rendering — a spuriously precise "13,412 lines" invites a CV bullet that
asserts more than the method supports.

**Complexity band** — additive score, then banded:

| Signal | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| source files | <30 | 30–149 | 150–599 | ≥600 |
| languages ≥5% share | ≤1 | 2–3 | ≥4 | — |
| practices (distinct) | 0 | 1–2 | 3–4 | ≥5 |
| commits | <50 | 50–299 | 300–1499 | ≥1500 |
| contributors | 1 | 2–4 | ≥5 | — |

Total 0–13 → `small` 0–2, `moderate` 3–5, `substantial` 6–9, `large` 10–13.
Signals that could not be collected (no token, degraded call) score 0 and the
band is rendered with "(from the signals available)" appended, so a
rate-limited run does not silently under-sell a repo as a confident "small".

### 10.c — Rendering, inside `_render_repo` — **implemented 2026-07-25**

The new block is inserted **after** the existing `Languages:` line and **before**
the README excerpt, so `split_repo_sections` / `render_repo_document` keep
tiling the document exactly (their round-trip test must still pass unchanged).
Target ≤14 lines per repo. Every line is omitted entirely when its data is
absent — never rendered as "unknown" or "0", which the extractor would read as
a fact.

```
Topics: langchain, rag, fastapi
Declared technologies (from requirements.txt, pyproject.toml): LangChain, LangGraph,
  FastAPI, Pydantic, PyTorch, SQLAlchemy
Domains implied by those declared dependencies: Agentic AI (langgraph, langchain),
  Deep Learning (torch), REST APIs (fastapi, uvicorn)
Other declared dependencies (no known technology mapping): tenacity, orjson, structlog
Code size: 412 KB across 214 source files (Python 361 KB, TypeScript 48 KB,
  Dockerfile 2 KB); approximately 13,000 lines, estimated from language byte counts
Structure: 31 directories, maximum path depth 6; 38 test files
Engineering practices: GitHub Actions CI, Docker, docker-compose, Automated tests
Activity: created 2023-02-11, last pushed 2026-07-20; 1,204 commits; 12 releases
Authorship: 5 contributors; the user authored 1,102 of 1,204 commits (primary author)
Scale and complexity: substantial (banded from the file, language, practice,
  commit and contributor counts listed above)
```

Wording is load-bearing and must not be "tidied" later:
- "**Declared** technologies (from *<file>*)" — states it came from a manifest,
  not from reading the code.
- "**Domains implied by those declared dependencies**" with the dependencies in
  parentheses — this is the only inferential line, and it carries its evidence.
- "**approximately** … **estimated from** language byte counts".
- "**banded from** the … counts listed above".

`skills/source-extraction/SKILL.md` gains one short section under the GitHub
rules: a declared-dependency list is a literal fact and may become skills and
`Project.technologies`; an *implied domain* may be extracted only together with
the dependencies named beside it, and never as a bare skill; an estimated or
banded figure may be restated only with its hedge intact.

### 10.d — Ownership-tier rules (unchanged guarantees) — **held 2026-07-25**

- `_render_external` gains **nothing**. External repos keep description +
  language + contribution scope + PR titles.
- The org tier keeps its existing preamble ("the projects themselves belong to
  {owner}"), and the new authorship line reinforces rather than dilutes it: a
  user with 40 of 3,000 commits renders as exactly that.
- "Authorship" wording maps commit share to `sole author` (1 contributor),
  `primary author` (user > 50%), `major contributor` (user > 20%), else
  `contributor` — the phrases the tailoring model needs so it writes "led"
  only where "led" is supported.

### 10.e — Cheap extras worth adding at the same time — **implemented 2026-07-25**

Ranked by JD-matching value per API call; all are free or near-free because the
payload is already in hand:

1. **`repo.topics`** — already present in the repo payload, **zero calls**, and
   they are literally hand-curated keywords (`machine-learning`, `distributed-systems`).
   Best value/cost ratio in the phase. Fallback `GET /repos/{full}/topics` only
   if the field is absent.
2. **Contribution window** — first/last commit date by the user (already
   partially collected as `_contributed_at`), giving "3 years working in Go",
   which is exactly how JDs phrase experience requirements.
3. **Contributor count + user's share** (§10.d) — led vs. contributed.
4. **Releases/tags count + `homepage`** — evidence of *shipped* software rather
   than a scratch repo; "production experience" claims rest on this.
5. **`archived` flag + `pushed_at`** — stops a dead 2019 repo being tailored as
   current work.
6. **First README paragraph, labelled "What it does"** — README is already
   fetched; gives the problem domain (fintech, medical imaging, compilers) that
   no dependency list can.
7. **`license.spdx_id`** — one line, occasionally matters for OSS-heavy roles.

Explicitly **not** doing: per-file source analysis, cyclomatic complexity,
PR-review activity, code-quality scores. High call cost, low marginal signal for
CV tailoring, and several would need the full source.

### 10.f — Config (`src/config.py`) — Env vars added in Phase 10 — **implemented 2026-07-25**

- `GITHUB_ANALYZE_DEPTH` (default `standard`) — `off` | `standard` (tree +
  manifests) | `deep` (adds contributors + releases, 2 more calls/repo).
- `GITHUB_MAX_ANALYZED_REPOS` (default `25`) — analyse the N most recently
  active owned/org repos; the remainder render exactly as they do today.
- `GITHUB_MAX_MANIFESTS_PER_REPO` (default `4`) — blob-fetch ceiling per repo.
- `GITHUB_LOC_MODE` (default `estimate`) — `estimate` | `exact` (tarball
  download and count, bandwidth-heavy) | `off`.

**Call budget.** Today ~2 calls/repo. `standard` adds ≤5, `deep` adds ≤7, so
25 analysed repos cost ≤175 extra calls — comfortable against the 5,000/hr
authenticated limit, impossible against the 60/hr anonymous one. Therefore:
**analysis is skipped entirely when no token is available**, logged once at
INFO. This is a hard gate, not a soft preference.

### 10.g — Token budget for the extraction LLM — **implemented 2026-07-25**

The added block is ~12–18 lines per repo. `GITHUB_REPOS_PER_EXTRACTION`
(default `10`) exists precisely because large GitHub documents already broke
structured output (a response with no tool call at all, losing the whole
source — see the Phase 5 note). Lower the effective default to **6 when
`GITHUB_ANALYZE_DEPTH != off`**, and confirm against a real account with ~50
repos before closing the phase. The Phase 9 staging editor is the safety valve:
the user sees the enriched document and can trim it before extraction runs.

### 10.h — Deferred, revisit only with evidence

Structured `Project.scale` / `Project.complexity` fields on the schema, so
tailoring can rank projects deterministically instead of reading prose. Blocked
on a real run showing that the tailoring model actually uses the prose form;
implementing it early costs changes in `src/models/schemas.py`,
`src/agents/synthesis.py`, `src/agents/tailoring.py`,
`src/tools/docx_renderer.py` and the profile editor UI for an unmeasured gain.

### Suggested build order

10.a (pure parsers — fully testable with no network) → 10.b (tree fetch,
scoring) → 10.c (rendering + skill update) → 10.e (extras) → 10.f/10.g (config,
budget) → docs.

### Tests

**`tests/unit/test_tech_manifest.py`** — new, no network:
- `requirements.txt` with extras, markers, comments, `-r` includes, editable
  installs, and pinned/unpinned versions → normalised names.
- `pyproject.toml` in both PEP 621 and poetry layouts; `setup.py`
  `install_requires`; `package.json` deps + devDeps; `pom.xml`; `go.mod`;
  `Cargo.toml`; `CMakeLists.txt` (`find_package` + `target_link_libraries`);
  `Makefile` with `-l` / `-I` / `pkg-config`.
- The alias table: `langgraph` → LangGraph with the Agentic AI domain; `torch`
  → PyTorch with Deep Learning; `fastapi` → FastAPI.
- **An unmapped dependency survives verbatim** in `unmapped`, never dropped.
- Malformed TOML/XML/JSON returns `[]` and does not raise.

**`tests/unit/test_repo_analysis.py`** — new, `httpx.MockTransport`:
- Tree fixture → expected `source_files` / `directories` / `max_depth` /
  `test_files` / `practices`, with `node_modules/` and `dist/` excluded.
- `truncated: true` → metadata-only result with `degraded_reason` set.
- Manifest fetches respect `GITHUB_MAX_MANIFESTS_PER_REPO` in priority order.
- Band boundaries: a fixture at each of `small`/`moderate`/`substantial`/`large`.
- Estimated lines exclude JSON/YAML/Markdown/Notebook bytes.
- A 403 on the tree returns `None` and logs a WARNING (caller falls back).

**`tests/unit/test_github_client.py`** — extend the existing `_handler`:
- An analysed owned repo renders the technology, size, structure, practices and
  complexity lines, with the required hedging words present.
- An **external** repo renders **no** analysis block (ownership guarantee).
- `GITHUB_ANALYZE_DEPTH=off` and "no token" both reproduce today's output byte
  for byte (regression guard for every existing rendering assertion).
- `GITHUB_MAX_ANALYZED_REPOS` leaves the surplus repos in the old format.
- An implied-domain line never appears without its parenthesised dependencies.
- `split_repo_sections` / `render_repo_document` round-trip **exactly** with the
  new lines present, and a README containing a fake `Declared technologies:`
  line still cannot fake a repo boundary.

### Docs to update (mandatory per CLAUDE.md)

- `TECHNICAL-DESIGN.md` — §3 GitHub ingestion rewritten for the tree-based
  analysis; `tech_manifest.py` and `repo_analysis.py` added to the component
  diagram and file layout; the "evidence beside every inference" rule recorded
  as a design constraint, not a style preference.
- `OPERATIONS.md` — the four new env vars in the table, the per-repo call
  budget, and the "no token ⇒ no analysis" gate.
- `PRODUCT-GUIDE.md` — richer GitHub projects; what the complexity band means
  and what it is computed from; the estimate caveat on line counts.
- `API-REFERENCE.md` — `POST /github/load` response gains
  `analyzed_repo_count`; no other signature change (note that explicitly).
- `PLAN.md` — this section, marked implemented per sub-step.
- `HISTORY.md` — one entry per merged sub-step, newest first.

### Verification (end of Phase 10)

With a real token, ingest an account holding at least one LLM/agent repo, one
C++ repo and one archived repo, then confirm in the Phase 9 staging window:

1. The LangChain/LangGraph repo lists **LangChain, LangGraph, FastAPI** under
   declared technologies and **Agentic AI / Deep Learning** only as implied
   domains **with** their dependencies named.
2. The C++ repo's technologies come from `CMakeLists.txt`/`Makefile`, not from
   `/languages`.
3. Every repo shows a size line with "approximately"/"estimated" intact and a
   complexity band consistent with the counts printed beside it.
4. External-tier repos show **no** analysis block.
5. Tailor against a JD naming "LangChain, agentic systems, FastAPI" and confirm
   the matching repos surface in `selected_projects` with those technologies —
   and that the validation gate raises **no** new flags (if it does, the
   rendering is over-claiming and the wording, not the gate, is wrong).
6. Re-run with `GITHUB_ANALYZE_DEPTH=off` and confirm the document is identical
   to the pre-Phase-10 output.
7. The token appears in no log line and in no file under `data/`.

---

## Docs sync (every phase, mandatory per CLAUDE.md)

- `TECHNICAL-DESIGN.md` — "Implementation notes" section per phase (two-graph split, JSON storage, interrupt design in Phase 4) + Mermaid diagrams of implemented graphs.
- `OPERATIONS.md` (new in Phase 1) — setup, env-vars table, docker/test commands; updated when Phase 3 adds LibreOffice and Phase 4 adds the frontend build.
- `API-REFERENCE.md` (new in Phase 1) — every endpoint added/changed per phase.
- `PRODUCT-GUIDE.md` (new in Phase 1) — user flows and current limitations, updated as phases remove limitations.
- `HISTORY.md` (new in Phase 1) — one table entry per change, newest first, required format.
- Project `CLAUDE.md` — replace "no code exists" section with real run/test commands in Phase 1.

## Test policy (per mandatory rules, applies to every phase)

1. **All existing tests pass** — each phase must leave the previous phases' suites green; no regressions.
2. **Removed tests announced** — none anticipated; if a phase obsoletes a test (e.g. Phase 4 replaces client-side review tests), it is named and the reason recorded in `HISTORY.md` before removal.
3. **New tests announced** — listed per phase above; every new code path ships with unit coverage, LLM calls mocked in unit tests, real-API paths under `@pytest.mark.integration`.
4. **Tests documented** — added/removed test files recorded in `HISTORY.md` and commands in `OPERATIONS.md`/`CLAUDE.md`.

## Verification (end of each phase)

- `pytest tests/unit/ -v` green; `pytest -m integration` with real keys as final gate.
- **Phase 1:** `docker compose up --build`; `curl -F cv=@sample.docx -F github_username=<user> localhost:8000/ingest` → inspect `CareerProfile` + `data/profiles/`; `POST /tailor` → confirm output only contains profile-sourced facts and an intentionally injected fake skill gets flagged.
- **Phase 1 (run tracking):** after an `/ingest` call, confirm the returned `run_id` has `data/sources/{run_id}/` holding the raw CV, `github.json`, `linkedin-summary.txt`, and `manifest.json`, and that `data/output/{run_id}/output.json` matches the returned profile.
- **Phase 2:** ingest a real LinkedIn export ZIP alongside a CV → conflicting dates appear in `conflicts`, not silently merged.
- **Phase 3:** tailor with `render=true` → open the .docx/.pdf, verify structure matches `TailoredCV` ordering.
- **Phase 4:** full browser flow from the Windows host (server on `0.0.0.0`): upload → edit profile → tailor → approve a flagged item → download rendered CV; verify a flagged run cannot render without approval.
- **Phase 5:** repeat the run that found the bugs — stage `CV.docx` and `CV.pdf` in **two separate picks** plus a LinkedIn export and a GitHub username with a per-request token — and confirm: both CVs appear in `data/sources/{run_id}/cv/` under distinct names and distinct source ids; the resulting `CareerProfile` contains GitHub projects (`projects` is non-empty when the account has repos); any repo that failed extraction is listed by name in the UI, absent from `github.json`, and still present in `github.raw.json`; and the token appears in no log line and in no file under `data/`.
- **Phase 6:** load `github-only` in the browser → its 56 GitHub projects are
  listed with links and technologies; click "Build profile" with new sources →
  the previous profile's fields, tailored CV and download links are gone before
  the new ones appear; click "Clear everything" → every input, the active
  profile line and the tailor result are empty; kill the API mid-session and
  refetch → the loaded profile stays on screen under a retryable banner instead
  of being replaced by the error.
