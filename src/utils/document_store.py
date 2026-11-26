"""Rendered-document store: ``data/users/{uid}/documents/{tailor_id}/``.

Third store alongside :mod:`src.utils.profile_store` (an evolving profile) and
:mod:`src.utils.run_store` (one ingest run), keyed per account by the owner's
``email`` (§14.8) and then by ``tailor_id`` — one `POST /tailor` execution. It
holds what that execution produced:

- ``cv.docx`` / ``cv.pdf`` and ``cover-letter.docx`` / ``cover-letter.pdf`` —
  the rendered documents served by ``GET /document/{tailor_id}``.
- ``tailor.json`` — the tailored CV, validation result and cover letter, so a
  downloaded document can be traced back to the claims that were checked.
- ``review.json`` — the flagged items a human was asked about (Phase 4),
  written when the graph pauses and kept afterwards as the record of what was
  put in front of them.
- ``chat.json`` — the CV chat session (Phase 10): current draft, pins, history
  and undo stack.
- ``saved/<name>.docx`` / ``.pdf`` — CVs the person saved from the chat under a
  name of their choosing. The name is validated against a strict character set
  and resolved inside ``saved/``, so it can never address another path.

Filenames are fixed per (kind, format) rather than caller-supplied, so a
document request can never address a path outside the tailor's directory.
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from src import config

logger = logging.getLogger(__name__)

_RESULT_NAME = "tailor.json"
_REVIEW_NAME = "review.json"
_CHAT_NAME = "chat.json"
_SAVED_DIR = "saved"
# Undo depth kept in chat.json — enough to back out of a bad run of edits
# without the file growing without bound.
CHAT_UNDO_LIMIT = 20

# A person-chosen file name for a saved CV: letters, digits, space, '.', '_',
# '-'; must start with a letter or digit (no hidden files, no "..").
_SAVED_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}")

# kind -> filename stem. A closed set: callers pick a kind, never a filename.
_STEMS = {"cv": "cv", "cover_letter": "cover-letter"}
_FORMATS = ("docx", "pdf")

# A tailor_id becomes a directory name under data/documents/, so restrict it to
# safe filename characters (same rule as profile ids).
_TAILOR_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def validate_tailor_id(tailor_id: str) -> str:
    """Return the id if it is a safe directory name.

    Raises:
        ValueError: If the id contains anything but letters, digits, ``-``, ``_``.
    """
    tailor_id = tailor_id.strip()
    if not _TAILOR_ID_RE.fullmatch(tailor_id):
        raise ValueError(
            "tailor_id must be 1-64 characters of letters, digits, '-' or '_'"
        )
    return tailor_id


def document_dir(email: str, tailor_id: str) -> Path:
    """Directory holding one tailoring run's rendered documents."""
    root = config.user_root(email) / "documents"
    path = root / validate_tailor_id(tailor_id)
    if not config.within(root, path):
        raise ValueError(f"tailor id {tailor_id!r} escapes the user root")
    return path


def document_path(email: str, tailor_id: str, kind: str, fmt: str) -> Path:
    """Path of one rendered document (existing or not).

    Args:
        email: The owner's user-id.
        tailor_id: The tailoring run id.
        kind: ``"cv"`` or ``"cover_letter"``.
        fmt: ``"docx"`` or ``"pdf"``.

    Raises:
        ValueError: On an unknown kind/format or an unsafe ``tailor_id``.
    """
    if kind not in _STEMS:
        raise ValueError(f"unknown document kind {kind!r} (expected: {', '.join(_STEMS)})")
    if fmt not in _FORMATS:
        raise ValueError(f"unknown document format {fmt!r} (expected: {', '.join(_FORMATS)})")
    return document_dir(email, tailor_id) / f"{_STEMS[kind]}.{fmt}"


def find_document(email: str, tailor_id: str, kind: str, fmt: str) -> Path:
    """Path of a rendered document that exists.

    Raises:
        FileNotFoundError: If it was never rendered (e.g. PDF conversion was
            unavailable, or the run was skipped by the validation gate).
        ValueError: On an unknown kind/format or an unsafe ``tailor_id``.
    """
    path = document_path(email, tailor_id, kind, fmt)
    if not path.exists():
        raise FileNotFoundError(f"no {kind}.{fmt} rendered for tailor {tailor_id}")
    return path


def list_documents(email: str, tailor_id: str) -> list[dict]:
    """Describe every rendered document for a tailoring run, CV first."""
    documents = []
    for kind in _STEMS:
        for fmt in _FORMATS:
            path = document_path(email, tailor_id, kind, fmt)
            if path.exists():
                documents.append(
                    {
                        "kind": kind,
                        "format": fmt,
                        "filename": path.name,
                        "size_bytes": path.stat().st_size,
                    }
                )
    return documents


def save_result(email: str, tailor_id: str, payload: dict) -> Path:
    """Save the tailoring run's JSON result next to its documents."""
    out_dir = document_dir(email, tailor_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / _RESULT_NAME
    path.write_text(
        json.dumps(
            {
                "tailor_id": tailor_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                **payload,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logger.debug("document_store: saved result for tailor %s -> %s", tailor_id, path)
    return path


def load_result(email: str, tailor_id: str) -> dict | None:
    """Read a tailoring run's saved result, or ``None`` if it was never written."""
    path = document_dir(email, tailor_id) / _RESULT_NAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_review(email: str, tailor_id: str, payload: dict) -> Path:
    """Save the review request a paused run put in front of a human."""
    out_dir = document_dir(email, tailor_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / _REVIEW_NAME
    path.write_text(
        json.dumps(
            {
                "created_at": datetime.now(timezone.utc).isoformat(),
                **payload,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    logger.debug("document_store: saved review for tailor %s -> %s", tailor_id, path)
    return path


def load_review(email: str, tailor_id: str) -> dict | None:
    """Read a run's review request, or ``None`` if it never paused for one."""
    path = document_dir(email, tailor_id) / _REVIEW_NAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def chat_path(email: str, tailor_id: str) -> Path:
    """Path of a tailoring run's CV chat session (existing or not)."""
    return document_dir(email, tailor_id) / _CHAT_NAME


def save_chat(email: str, tailor_id: str, payload: dict) -> Path:
    """Persist a CV chat session (a serialized `ChatSession`)."""
    path = chat_path(email, tailor_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.debug("document_store: saved chat for tailor %s -> %s", tailor_id, path)
    return path


def load_chat(email: str, tailor_id: str) -> dict | None:
    """Read a run's CV chat session, or ``None`` if none was started."""
    path = chat_path(email, tailor_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def validate_saved_name(name: str) -> str:
    """Normalize a person-chosen CV file name to a safe stem.

    Surrounding whitespace and a trailing ``.docx`` / ``.pdf`` are dropped, so
    "My CV.docx" and "My CV" name the same file.

    Raises:
        ValueError: If the name is empty, too long, or has unsafe characters.
    """
    stem = (name or "").strip()
    for ext in (".docx", ".pdf"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)].rstrip()
    if not _SAVED_NAME_RE.fullmatch(stem) or ".." in stem:
        raise ValueError(
            "file name must be 1-80 characters of letters, digits, spaces, "
            "'.', '_' or '-', starting with a letter or digit"
        )
    return stem


def saved_path(email: str, tailor_id: str, name: str, fmt: str) -> Path:
    """Path of a CV saved from the chat as ``<name>.<fmt>`` (existing or not).

    Raises:
        ValueError: On an unsafe name/``tailor_id`` or an unknown format.
    """
    if fmt not in _FORMATS:
        raise ValueError(f"unknown document format {fmt!r} (expected: {', '.join(_FORMATS)})")
    root = document_dir(email, tailor_id) / _SAVED_DIR
    path = root / f"{validate_saved_name(name)}.{fmt}"
    if not config.within(root, path):
        raise ValueError(f"file name {name!r} escapes the saved directory")
    return path


def list_saved(email: str, tailor_id: str, name: str) -> list[dict]:
    """Describe the files saved under one name (docx first, pdf if converted)."""
    documents = []
    for fmt in _FORMATS:
        path = saved_path(email, tailor_id, name, fmt)
        if path.exists():
            documents.append(
                {
                    "kind": "cv",
                    "format": fmt,
                    "filename": path.name,
                    "size_bytes": path.stat().st_size,
                }
            )
    return documents
