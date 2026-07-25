"""Phase 9: staging a GitHub source, editing it, and ingesting what was reviewed.

The GitHub client is monkeypatched throughout (no network), and the ingestion
graph is faked, so these tests cover exactly the route/store behaviour: what
lands on disk, what the manifest says about it, and what reaches the graph.
"""

import json

import pytest
from fastapi.testclient import TestClient

from src import config
from src.api import routes
from src.api.main import create_app
from src.models.schemas import SourceDocument
from tests.unit.test_api import SINGLE_EMAIL, FakeIngestionGraph, _ur

DOCUMENT = (
    "GitHub profile: alice\n"
    "\n## Owned repositories\n"
    "Repositories owned by the user's personal account.\n"
    "\n### Repository: alice/one\nDescription: first\n"
    "\n### Repository: alice/two\nDescription: second\n"
)


@pytest.fixture
def client(data_dir, monkeypatch):
    monkeypatch.setattr(config, "FRONTEND_DIR", data_dir / "no-frontend")
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    return TestClient(create_app())


@pytest.fixture
def fetch_calls(monkeypatch):
    """Record every `fetch_github_profile` call; the document is fixed."""
    calls: list = []

    def fake_fetch(username, client=None, token=None):
        calls.append({"username": username, "token": token})
        return SourceDocument(
            id=f"github:{username}", source_type="github", raw_text=DOCUMENT
        )

    monkeypatch.setattr(routes, "fetch_github_profile", fake_fetch)
    return calls


def _staged_path(run_id: str):
    return _ur() / "sources" / run_id / "github" / "github.json"


def _load(client, run_id="run-gh", **extra):
    return client.post(
        "/github/load",
        data={"job_id": run_id, "github_username": "alice", **extra},
    )


# --------------------------------------------------------------------------
# POST /github/load
# --------------------------------------------------------------------------


def test_load_archives_the_document_and_reports_its_repos(client, fetch_calls):
    resp = _load(client)

    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == "run-gh"
    assert body["source_id"] == "github:alice"
    assert body["username"] == "alice"
    assert body["raw_text"] == DOCUMENT
    assert body["repo_count"] == 2
    assert body["size_bytes"] == len(DOCUMENT.encode("utf-8"))

    stored = json.loads(_staged_path("run-gh").read_text())
    assert stored["raw_text"] == DOCUMENT
    assert stored["source_type"] == "github"


def test_load_writes_a_manifest_for_the_staged_run(client, fetch_calls):
    _load(client)

    manifest = json.loads((_ur() / "sources" / "run-gh" / "manifest.json").read_text())
    assert manifest["run_id"] == "run-gh"
    # Nothing has been built from it yet.
    assert manifest["profile_id"] is None
    (entry,) = manifest["sources"]
    assert entry["category"] == "github"
    assert entry["source_id"] == "github:alice"
    assert entry["sha256"]


def test_load_mints_a_run_id_when_none_is_given(client, fetch_calls):
    body = client.post("/github/load", data={"github_username": "alice"}).json()

    assert body["run_id"]
    assert _staged_path(body["run_id"]).exists()


def test_load_passes_the_per_request_token_but_never_stores_it(client, fetch_calls):
    _load(client, github_token="ghp-secret-value")

    assert fetch_calls == [{"username": "alice", "token": "ghp-secret-value"}]
    for path in (_ur()).rglob("*"):
        if path.is_file():
            assert b"ghp-secret-value" not in path.read_bytes()


def test_load_without_a_token_falls_back_to_the_configured_one(client, fetch_calls):
    _load(client, github_token="  ")

    # `None`, not `""` — fetch_github_profile then uses config.GITHUB_TOKEN.
    assert fetch_calls == [{"username": "alice", "token": None}]


def test_load_rejects_a_blank_username(client, fetch_calls):
    resp = client.post("/github/load", data={"github_username": "   "})

    assert resp.status_code == 400
    assert fetch_calls == []


def test_load_rejects_an_escaping_run_id_before_calling_github(client, fetch_calls):
    resp = client.post(
        "/github/load", data={"job_id": "../../etc", "github_username": "alice"}
    )

    assert resp.status_code == 400
    assert fetch_calls == []


# --------------------------------------------------------------------------
# PUT /github/{run_id}
# --------------------------------------------------------------------------


def test_edit_rewrites_raw_text_and_keeps_the_as_fetched_copy(client, fetch_calls):
    _load(client)
    edited = DOCUMENT.split("\n### Repository: alice/two")[0]

    resp = client.put("/github/run-gh", json={"raw_text": edited})

    assert resp.status_code == 200
    body = resp.json()
    assert body["repo_count"] == 1
    assert body["size_bytes"] == len(edited.encode("utf-8"))

    stored = json.loads(_staged_path("run-gh").read_text())
    assert stored["raw_text"] == edited
    # Server-owned fields survive the edit untouched.
    assert stored["id"] == "github:alice"
    assert stored["source_type"] == "github"

    as_fetched = json.loads(_staged_path("run-gh").with_suffix(".raw.json").read_text())
    assert as_fetched["raw_text"] == DOCUMENT


def test_second_edit_does_not_clobber_the_as_fetched_copy(client, fetch_calls):
    _load(client)

    client.put("/github/run-gh", json={"raw_text": "first edit"})
    client.put("/github/run-gh", json={"raw_text": "second edit"})

    as_fetched = json.loads(_staged_path("run-gh").with_suffix(".raw.json").read_text())
    assert as_fetched["raw_text"] == DOCUMENT
    assert json.loads(_staged_path("run-gh").read_text())["raw_text"] == "second edit"


def test_edit_refreshes_the_manifest_checksum(client, fetch_calls):
    _load(client)
    before = json.loads((_ur() / "sources" / "run-gh" / "manifest.json").read_text())

    resp = client.put("/github/run-gh", json={"raw_text": "trimmed"})

    manifest = json.loads((_ur() / "sources" / "run-gh" / "manifest.json").read_text())
    (entry,) = manifest["sources"]
    assert entry["source_id"] == "github:alice"
    assert entry["sha256"] != before["sources"][0]["sha256"]
    assert entry["sha256"] == resp.json()["sha256"]


def test_edit_rejects_an_empty_document(client, fetch_calls):
    _load(client)

    resp = client.put("/github/run-gh", json={"raw_text": "   \n "})

    assert resp.status_code == 400
    # The staged document is untouched — and no sidecar was created either.
    assert json.loads(_staged_path("run-gh").read_text())["raw_text"] == DOCUMENT
    assert not _staged_path("run-gh").with_suffix(".raw.json").exists()


def test_edit_rejects_an_oversized_document(client, fetch_calls):
    _load(client)

    resp = client.put(
        "/github/run-gh", json={"raw_text": "x" * (routes._MAX_GITHUB_DOC_BYTES + 1)}
    )

    assert resp.status_code == 400
    assert json.loads(_staged_path("run-gh").read_text())["raw_text"] == DOCUMENT


def test_edit_of_an_unstaged_run_is_404(client):
    assert client.put("/github/never", json={"raw_text": "x"}).status_code == 404


def test_edit_with_an_escaping_run_id_is_400(client):
    resp = client.put("/github/..%2F..%2Fetc", json={"raw_text": "x"})

    assert resp.status_code in (400, 404)


# --------------------------------------------------------------------------
# POST /ingest with use_staged_github
# --------------------------------------------------------------------------


def test_ingest_uses_the_edited_document_and_never_refetches(
    client, fetch_calls, monkeypatch, sample_profile
):
    _load(client)
    edited = DOCUMENT.split("\n### Repository: alice/two")[0]
    client.put("/github/run-gh", json={"raw_text": edited})
    fetch_calls.clear()

    fake = FakeIngestionGraph(
        {"profile": sample_profile, "profile_id": "abc123", "version": 1}
    )
    monkeypatch.setattr(routes, "build_ingestion_graph", lambda: fake)

    resp = client.post(
        "/ingest",
        data={
            "job_id": "run-gh",
            "use_staged_github": "true",
            # A username left in the form is a display value only when staged.
            "github_username": "alice",
        },
    )

    assert resp.status_code == 200
    assert fetch_calls == []
    (source,) = fake.received_state["sources"]
    assert source.source_type == "github"
    assert source.raw_text == edited
    # stored_path points at the archived copy, so extraction pruning still works.
    assert source.stored_path == str(_staged_path("run-gh"))


def test_ingest_of_a_staged_run_keeps_one_run_directory(
    client, fetch_calls, monkeypatch, sample_profile
):
    _load(client)
    fake = FakeIngestionGraph(
        {"profile": sample_profile, "profile_id": "abc123", "version": 1}
    )
    monkeypatch.setattr(routes, "build_ingestion_graph", lambda: fake)

    client.post(
        "/ingest",
        data={"job_id": "run-gh", "use_staged_github": "true", "free_text": "notes"},
    )

    assert [p.name for p in (_ur() / "sources").iterdir()] == ["run-gh"]
    manifest = json.loads((_ur() / "sources" / "run-gh" / "manifest.json").read_text())
    categories = {e["category"] for e in manifest["sources"]}
    assert categories == {"github", "linkedin"}


def test_ingest_without_a_staged_document_is_400(client, monkeypatch, sample_profile):
    fake = FakeIngestionGraph(
        {"profile": sample_profile, "profile_id": "abc123", "version": 1}
    )
    monkeypatch.setattr(routes, "build_ingestion_graph", lambda: fake)

    resp = client.post(
        "/ingest", data={"job_id": "run-none", "use_staged_github": "true"}
    )

    # 400, not 404: the caller asked to ingest something that was never staged.
    # Building a profile *without* GitHub after the user curated it is the
    # failure mode worth being loud about.
    assert resp.status_code == 400
    assert fake.received_state is None
