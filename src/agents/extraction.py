"""extract_source node — per-source structured extraction (Haiku)."""

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from src import config
from src.agents.llm import make_llm
from src.agents.skills import resolve_skill
from src.chains.prompts import extraction_prompt
from src.models.schemas import (
    Experience,
    Project,
    Skill,
    SourceDocument,
    SourceExtraction,
)
from src.tools.github_client import RepoChunk, render_repo_document, split_repo_sections

logger = logging.getLogger(__name__)

# Fields of SourceExtraction whose elements can be salvaged one at a time.
_ITEM_MODELS: dict[str, type[BaseModel]] = {
    "experiences": Experience,
    "projects": Project,
    "skills": Skill,
}


@dataclass
class ExtractionResult:
    """What one source yielded, plus what it cost to get there.

    Attributes:
        extraction: The merged structured extraction for the source.
        errors: One entry per item that could not be extracted, shaped for the
            API/UI: ``{"source", "repo", "reason"}``. ``repo`` is ``None`` when
            the failure was not attributable to a single repository.
        pruned_text: The source document rewritten without the failed repos, or
            ``None`` when nothing was dropped and the archive should stand as
            fetched.
    """

    extraction: SourceExtraction
    errors: list[dict] = field(default_factory=list)
    pruned_text: str | None = None


@dataclass
class _Draw:
    """One extraction call's result, and what salvaging it cost.

    Attributes:
        extraction: The extraction this call produced.
        dropped: Names of top-level fields salvage had to discard, empty when
            the response came back clean. A non-empty list means the answer is
            lossy — worth re-asking rather than accepting.
    """

    extraction: SourceExtraction
    dropped: list[str] = field(default_factory=list)


def extract_one(source: SourceDocument) -> ExtractionResult:
    """Run the extraction LLM on a single source document.

    The `source` field of every extracted experience/project is overwritten
    with the document id afterwards, so traceability never depends on the
    model following instructions.

    The strict `SourceExtraction` is still the tool schema handed to the model
    (it is what steers the output), but the response is requested with
    `include_raw=True` so a `ValidationError` is surfaced rather than raised.
    On that path the extraction is rebuilt item by item and only the offending
    entries are dropped — one malformed repo must not discard the other 29.

    A GitHub source is extracted a batch of repos at a time rather than in one
    call (see :func:`_extract_github`), because one document holding every repo
    asks for more structured output than the model reliably returns.

    Raises:
        ValidationError: if the response cannot be parsed and salvage recovers
            nothing usable. A silently empty profile is worse than an error.
    """
    logger.debug(
        "extract[%s]: type=%s, input %d chars, model=%s",
        source.id,
        source.source_type,
        len(source.raw_text),
        config.EXTRACTION_MODEL,
    )
    if source.source_type == "github":
        result = _extract_github(source)
    else:
        result = ExtractionResult(_extract_text(source, source.raw_text))

    extraction = result.extraction
    for exp in extraction.experiences:
        exp.source = source.id
    for proj in extraction.projects:
        proj.source = source.id
    logger.debug(
        "extract[%s]: %d experiences, %d projects, %d skills, %d education, "
        "%d certifications",
        source.id,
        len(extraction.experiences),
        len(extraction.projects),
        len(extraction.skills),
        len(extraction.education),
        len(extraction.certifications),
    )
    logger.debug(
        "extract[%s]: result:\n%s", source.id, extraction.model_dump_json(indent=2)
    )
    return result


def _extract_text(source: SourceDocument, raw_text: str) -> SourceExtraction:
    """Extract `raw_text`, re-issuing the call while the response is unusable.

    Structured output is sampled, so an unusable response is a property of the
    draw and not of the document: the repo that motivated this retry produced
    valid tool arguments on 40 of 42 attempts, and was dropped on one bad draw
    of the two. `EXTRACTION_MAX_ATTEMPTS` bounds the re-issues; only parse and
    validation failures are retried, because a provider or transport error will
    not be fixed by asking the same question again.

    A draw that salvage had to *partially* discard (the same provider glitch also
    arrives as `"skills": "false"`, costing that whole field) is re-asked too —
    it is a lossy answer, not a failed one, so it is kept as a floor and only
    returned if no later attempt does better.
    """
    partial: _Draw | None = None
    last: ValidationError | ValueError | None = None
    for attempt in range(1, config.EXTRACTION_MAX_ATTEMPTS + 1):
        try:
            draw = _invoke_extraction(source, raw_text)
        except (ValidationError, ValueError) as exc:
            last = exc
            logger.warning(
                "extract[%s]: attempt %d/%d produced no usable output: %s",
                source.id,
                attempt,
                config.EXTRACTION_MAX_ATTEMPTS,
                short_reason(exc),
            )
            continue
        if not draw.dropped:
            return draw.extraction
        partial = partial or draw
        logger.warning(
            "extract[%s]: attempt %d/%d lost field(s) %s to salvage, re-asking",
            source.id,
            attempt,
            config.EXTRACTION_MAX_ATTEMPTS,
            ", ".join(draw.dropped),
        )
    if partial is not None:
        logger.warning(
            "extract[%s]: keeping the partial extraction (field(s) %s lost)",
            source.id,
            ", ".join(partial.dropped),
        )
        return partial.extraction
    assert last is not None  # the loop runs at least once (config clamps to >= 1)
    raise last


def _invoke_extraction(source: SourceDocument, raw_text: str) -> _Draw:
    """One extraction call over `raw_text`, presented as `source`."""
    llm = make_llm(
        config.EXTRACTION_MODEL, temperature=config.EXTRACTION_TEMPERATURE
    ).with_structured_output(SourceExtraction, include_raw=True)
    response = llm.invoke(
        [
            (
                "system",
                extraction_prompt.SYSTEM.format(
                    skill=resolve_skill("source-extraction"),
                    source_id=source.id,
                ),
            ),
            (
                "user",
                extraction_prompt.USER.format(
                    source_type=source.source_type,
                    source_id=source.id,
                    structured=_structured_block(source),
                    raw_text=raw_text,
                ),
            ),
        ]
    )
    return _parse_response(response, source.id)


def _extract_github(source: SourceDocument) -> ExtractionResult:
    """Extract a GitHub source a batch of repos at a time, isolating failures.

    One `github_username` produces exactly one document holding every repo, so
    a failure anywhere in it previously cost the whole source — ~50 repos lost
    because the model returned a message with no tool call. Repos are therefore
    extracted `GITHUB_REPOS_PER_EXTRACTION` at a time, and a failed batch is
    retried **one repo at a time** so the blame lands on a specific repository
    instead of on the other forty-nine.

    Every batch document carries the header and the tier headings of the repos
    in it, because those headings are what tell the extractor whether a repo is
    the user's own work or someone else's project they contributed to.
    """
    header, chunks = split_repo_sections(source.raw_text)
    if not chunks:
        # No repo structure to split on (e.g. an account with no repos) — this
        # is an ordinary single-call document.
        return ExtractionResult(_extract_text(source, source.raw_text))

    size = max(1, config.GITHUB_REPOS_PER_EXTRACTION)
    batches = [chunks[i : i + size] for i in range(0, len(chunks), size)]
    logger.debug(
        "extract[%s]: %d repos in %d batches of up to %d",
        source.id,
        len(chunks),
        len(batches),
        size,
    )

    parts: list[SourceExtraction] = []
    kept: list[RepoChunk] = []
    errors: list[dict] = []
    for index, batch in enumerate(batches, start=1):
        try:
            parts.append(_extract_text(source, render_repo_document(header, batch)))
            kept.extend(batch)
            continue
        except Exception as exc:  # noqa: BLE001 — isolate, then attribute
            logger.warning(
                "extract[%s]: batch %d/%d (%s) failed, retrying its %d repos "
                "one at a time: %s",
                source.id,
                index,
                len(batches),
                ", ".join(chunk.repo for chunk in batch),
                len(batch),
                exc,
            )
        for chunk in batch:
            try:
                parts.append(
                    _extract_text(source, render_repo_document(header, [chunk]))
                )
                kept.append(chunk)
            except Exception as exc:  # noqa: BLE001 — one repo must not be fatal
                logger.error(
                    "extract[%s]: repo %s could not be extracted, dropping it: %s",
                    source.id,
                    chunk.repo,
                    exc,
                )
                errors.append(
                    {
                        "source": source.id,
                        "repo": chunk.repo,
                        "reason": short_reason(exc),
                    }
                )

    if not parts:
        raise ValueError(
            f"extraction[{source.id}] failed for all {len(chunks)} repositories"
        )
    if errors:
        logger.warning(
            "extract[%s]: %d of %d repos extracted, %d dropped: %s",
            source.id,
            len(kept),
            len(chunks),
            len(errors),
            ", ".join(err["repo"] for err in errors),
        )
    return ExtractionResult(
        extraction=_merge_extractions(parts),
        errors=errors,
        # Only rewrite the archive when something was actually dropped; an
        # untouched document re-renders byte-identically, so this is about
        # intent, not bytes.
        pruned_text=render_repo_document(header, kept) if errors else None,
    )


def _merge_extractions(parts: list[SourceExtraction]) -> SourceExtraction:
    """Combine per-batch extractions of one source into a single extraction.

    List fields concatenate; the scalar identity fields take the first non-empty
    value seen. Duplicates across batches (the same skill named in several
    repos) are left for synthesis, which already dedupes across sources.
    """
    if len(parts) == 1:
        return parts[0]
    merged = SourceExtraction()
    for part in parts:
        merged.name = merged.name or part.name
        merged.headline = merged.headline or part.headline
        merged.contact = merged.contact or part.contact
        merged.experiences.extend(part.experiences)
        merged.projects.extend(part.projects)
        merged.education.extend(part.education)
        merged.skills.extend(part.skills)
        merged.certifications.extend(part.certifications)
    return merged


def short_reason(exc: Exception) -> str:
    """One-line failure reason, short enough for an API response and a UI list."""
    reason = " ".join(str(exc).split())
    return reason[:200] if reason else exc.__class__.__name__


def _structured_block(source: SourceDocument) -> str:
    """Render the authoritative-records block for a source that carries one.

    Sources parsed from an official data export (Phase 2: LinkedIn) hand the
    model exported records rather than prose; those beat the flattened text
    rendering. Prose sources (CVs, GitHub, free text) get an empty block, so
    their prompt is byte-for-byte what it was before.
    """
    if not source.structured_fields:
        return ""
    return extraction_prompt.STRUCTURED.format(
        source_type=source.source_type,
        structured_fields=json.dumps(
            source.structured_fields, indent=2, ensure_ascii=False
        ),
    )


def _parse_response(response: Any, source_id: str) -> _Draw:
    """Unwrap an `include_raw=True` response, salvaging items if it failed."""
    if isinstance(response, SourceExtraction):  # provider ignored include_raw
        return _Draw(response)
    error = response.get("parsing_error")
    parsed = response.get("parsed")
    if error is None and parsed is not None:
        return _Draw(parsed)
    raw = response.get("raw")
    logger.warning(
        "extract[%s]: structured output failed to validate, attempting "
        "item-level salvage: error=%s; %s",
        source_id,
        error,
        _diagnostics(raw),
    )
    return _salvage(raw, source_id, error)


def _diagnostics(raw: Any) -> str:
    """Why a response was unusable, in terms a log reader can act on.

    Both `parsed` and `parsing_error` come back `None` when the model returns a
    message with no *parseable* tool call — the failure that lost a 50-repo
    GitHub source and logged only `: None`. The provider metadata is where the
    actual cause lives (a `max_tokens` finish reason, a refusal in the content),
    so it is reported rather than the empty error. `invalid_tool_calls` is
    reported alongside `tool_calls` because `tool_calls=0` on its own reads as
    "the model answered nothing" when the truth was "the model answered with
    JSON that did not parse".
    """
    if raw is None:
        return "no raw response"
    metadata = getattr(raw, "response_metadata", None) or {}
    content = getattr(raw, "content", "") or ""
    if not isinstance(content, str):
        content = str(content)
    return (
        f"tool_calls={len(getattr(raw, 'tool_calls', None) or [])}, "
        f"invalid_tool_calls={_invalid_summary(raw)}, "
        f"finish_reason={metadata.get('finish_reason') or metadata.get('stop_reason')!r}, "
        f"usage={getattr(raw, 'usage_metadata', None)}, "
        f"response_metadata={metadata}, "
        f"content[:300]={content[:300]!r}"
    )


def _invalid_summary(raw: Any) -> str:
    """Count of malformed tool calls, with the first one's parse error."""
    invalid = getattr(raw, "invalid_tool_calls", None) or []
    if not invalid:
        return "0"
    first = invalid[0] if isinstance(invalid[0], dict) else {}
    reason = " ".join(str(first.get("error") or "").split())[:200]
    return f"{len(invalid)} (args={len(first.get('args') or '')} chars, error={reason!r})"


def _salvage(raw: Any, source_id: str, error: Exception | None) -> _Draw:
    """Rebuild a `SourceExtraction` field by field from raw tool-call args.

    List fields of extraction items are validated one element at a time so a
    single bad entry costs only itself. Anything that cannot be salvaged at
    all re-raises `error`.

    Whole fields that had to be discarded are reported back on the `_Draw` so
    the caller can re-ask; dropped *items* are not, because item-level salvage
    is the intended behavior for a single malformed entry among many.
    """
    args = _tool_call_args(raw)
    if args is None:
        logger.error(
            "extract[%s]: no parseable tool-call arguments to salvage from; %s",
            source_id,
            _diagnostics(raw),
        )
        raise error or ValueError(f"extraction[{source_id}] returned no usable output")

    fields: dict[str, Any] = {}
    attempted = recovered = 0
    dropped: list[str] = []
    for field, value in args.items():
        if field not in SourceExtraction.model_fields:
            continue
        value = _decode_nested_json(value)
        item_model = _ITEM_MODELS.get(field)
        if item_model is not None and isinstance(value, list):
            attempted += len(value)
            items = _salvage_items(value, item_model, field, source_id)
            recovered += len(items)
            fields[field] = items
        elif _field_is_valid(field, value):
            fields[field] = value
        else:
            dropped.append(field)
            logger.warning(
                "extract[%s]: dropped unparseable field %r", source_id, field
            )

    if attempted and not recovered:
        logger.error(
            "extract[%s]: salvage recovered none of %d items", source_id, attempted
        )
        raise error or ValueError(f"extraction[{source_id}] returned no usable items")
    try:
        extraction = SourceExtraction.model_validate(fields)
    except ValidationError:
        logger.error("extract[%s]: salvaged fields still do not validate", source_id)
        raise error or ValueError(f"extraction[{source_id}] returned no usable output")
    if dropped and not _has_content(extraction):
        # Every content field was dropped, so `attempted` never counted anything
        # and the checks above pass on an extraction holding nothing but a name.
        # Returning it counts the source as extracted and loses it silently —
        # the failure the caller must see, so it can retry or report a skip.
        logger.error(
            "extract[%s]: every content field was unparseable (%s), nothing left",
            source_id,
            ", ".join(dropped),
        )
        raise error or ValueError(f"extraction[{source_id}] returned no usable output")
    logger.warning(
        "extract[%s]: salvaged %d of %d items", source_id, recovered, attempted
    )
    return _Draw(extraction, dropped)


def _decode_nested_json(value: Any) -> Any:
    """Decode a field whose list/object value came back as a JSON string.

    Observed from a provider under structured output: `projects` arrived as the
    string `'[{"name": "playbook", ...}]'` rather than as a list. The strict
    schema rejects it, and salvage used to drop the whole field.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


def _has_content(extraction: SourceExtraction) -> bool:
    """Whether an extraction carries anything beyond identity fields."""
    return bool(
        extraction.experiences
        or extraction.projects
        or extraction.education
        or extraction.skills
        or extraction.certifications
    )


def _tool_call_args(raw: Any) -> dict | None:
    """Pull the first tool call's arguments off a raw LLM message.

    LangChain splits tool calls on one message into two lists: `tool_calls`
    holds the ones whose arguments parsed as JSON, and `invalid_tool_calls`
    holds the rest with their arguments still as the raw string the provider
    sent. Only reading the first list is what dropped a repo whose arguments
    were complete but carried one extra `}` — so the malformed list is read too,
    and its string is repaired before being given up on.
    """
    tool_calls = getattr(raw, "tool_calls", None) or []
    if tool_calls:
        args = tool_calls[0].get("args") if isinstance(tool_calls[0], dict) else None
        if isinstance(args, dict):
            return args
    return _repaired_args(raw)


def _repaired_args(raw: Any) -> dict | None:
    """Recover a JSON object from a malformed tool call's argument string.

    Two repairs, both observed in production: arguments that parse once the
    trailing garbage after the closing brace is ignored (`Extra data:` — a
    stray `}`), and arguments preceded by prose. Anything else is left to fail.
    """
    for invalid in getattr(raw, "invalid_tool_calls", None) or []:
        text = invalid.get("args") if isinstance(invalid, dict) else None
        if not isinstance(text, str) or not text.strip():
            continue
        args = _first_json_object(text)
        if args is not None:
            logger.warning(
                "extract: repaired malformed tool-call arguments (%d chars, "
                "provider error: %s)",
                len(text),
                " ".join(str(invalid.get("error") or "").split())[:120],
            )
            return args
    return None


def _first_json_object(text: str) -> dict | None:
    """The first complete JSON object in `text`, ignoring anything after it."""
    start = text.find("{")
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _salvage_items(
    values: list, item_model: type[BaseModel], field: str, source_id: str
) -> list:
    """Validate list elements individually, logging and dropping the failures."""
    items = []
    for index, value in enumerate(values):
        try:
            items.append(item_model.model_validate(value))
        except ValidationError as exc:
            name = value.get("name") if isinstance(value, dict) else None
            logger.warning(
                "extract[%s]: dropped %s[%d] (name=%r): %s",
                source_id,
                field,
                index,
                name,
                exc,
            )
    return items


def _field_is_valid(field: str, value: Any) -> bool:
    """Whether one top-level field survives validation on its own."""
    try:
        SourceExtraction.model_validate({field: value})
    except ValidationError:
        return False
    return True
