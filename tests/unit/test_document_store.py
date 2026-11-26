"""Rendered-document store: fixed filenames, id safety, result roundtrip."""

import pytest

from src import config
from src.utils import document_store
from tests.conftest import TEST_EMAIL


def test_document_path_is_fixed_per_kind_and_format(data_dir):
    assert document_store.document_path(TEST_EMAIL, "t1", "cv", "docx").name == "cv.docx"
    assert (
        document_store.document_path(TEST_EMAIL, "t1", "cover_letter", "pdf").name
        == "cover-letter.pdf"
    )
    # The directory sits under the per-user root, not the legacy top level.
    assert document_store.document_dir(TEST_EMAIL, "t1").parent.parent == config.user_root(
        TEST_EMAIL
    )


def test_unknown_kind_or_format_raises(data_dir):
    with pytest.raises(ValueError, match="unknown document kind"):
        document_store.document_path(TEST_EMAIL, "t1", "portfolio", "docx")
    with pytest.raises(ValueError, match="unknown document format"):
        document_store.document_path(TEST_EMAIL, "t1", "cv", "rtf")


def test_unsafe_tailor_id_raises(data_dir):
    # The id becomes a directory name — traversal must not reach the filesystem.
    with pytest.raises(ValueError, match="tailor_id must be"):
        document_store.document_dir(TEST_EMAIL, "../../etc/passwd")


def test_find_document_raises_when_not_rendered(data_dir):
    with pytest.raises(FileNotFoundError, match="no cv.pdf rendered"):
        document_store.find_document(TEST_EMAIL, "t1", "cv", "pdf")


def test_list_documents_reports_only_what_exists(data_dir):
    assert document_store.list_documents(TEST_EMAIL, "t1") == []
    path = document_store.document_path(TEST_EMAIL, "t1", "cv", "docx")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"docx bytes")

    (entry,) = document_store.list_documents(TEST_EMAIL, "t1")
    assert entry == {
        "kind": "cv",
        "format": "docx",
        "filename": "cv.docx",
        "size_bytes": 10,
    }
    assert document_store.find_document(TEST_EMAIL, "t1", "cv", "docx") == path


def test_result_roundtrip(data_dir):
    assert document_store.load_result(TEST_EMAIL, "t1") is None
    document_store.save_result(TEST_EMAIL, "t1", {"profile_id": "alice", "render_skipped": None})
    result = document_store.load_result(TEST_EMAIL, "t1")
    assert result["tailor_id"] == "t1"
    assert result["profile_id"] == "alice"
    assert result["created_at"]


# --- CV chat (Phase 10) --------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "stem"),
    [("My CV", "My CV"), (" acme-v2.docx ", "acme-v2"), ("cv.final.PDF", "cv.final")],
)
def test_saved_names_are_normalized(given, stem):
    assert document_store.validate_saved_name(given) == stem


@pytest.mark.parametrize("bad", ["", "../x", ".hidden", "a/b", "a\\b", "x" * 81, "a..b"])
def test_unsafe_saved_names_are_rejected(bad):
    with pytest.raises(ValueError):
        document_store.validate_saved_name(bad)


def test_saved_path_lives_under_the_runs_saved_dir(data_dir):
    path = document_store.saved_path(TEST_EMAIL, "t1", "Acme CV", "docx")
    assert path.name == "Acme CV.docx"
    assert path.parent == document_store.document_dir(TEST_EMAIL, "t1") / "saved"
    with pytest.raises(ValueError, match="unknown document format"):
        document_store.saved_path(TEST_EMAIL, "t1", "Acme CV", "txt")


def test_list_saved_describes_existing_files(data_dir):
    path = document_store.saved_path(TEST_EMAIL, "t1", "Acme CV", "docx")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"docx")
    assert document_store.list_saved(TEST_EMAIL, "t1", "Acme CV") == [
        {"kind": "cv", "format": "docx", "filename": "Acme CV.docx", "size_bytes": 4}
    ]


def test_chat_roundtrip(data_dir):
    assert document_store.load_chat(TEST_EMAIL, "t1") is None
    document_store.save_chat(TEST_EMAIL, "t1", {"tailor_id": "t1"})
    assert document_store.load_chat(TEST_EMAIL, "t1") == {"tailor_id": "t1"}


def test_chat_json_is_written_under_data_dir(data_dir):
    """chat.json lands in the DATA_DIR tree (the host-mounted ./data), not elsewhere."""
    path = document_store.save_chat(TEST_EMAIL, "t1", {"tailor_id": "t1"})
    assert path == config.user_root(TEST_EMAIL) / "documents" / "t1" / "chat.json"
    assert path.resolve().is_relative_to(data_dir.resolve())
    assert path.exists()


def test_compose_bind_mounts_data_dir_from_the_host():
    """The container's DATA_DIR is a host folder, so chat.json persists outside it."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    assert "./data:/app/data" in compose
    assert "DATA_DIR=/app/data" in compose or "DATA_DIR: /app/data" in compose
