"""Repository depth analysis with a mocked httpx transport — no network."""

import base64

import httpx
import pytest

from src import config
from src.tools import repo_analysis
from src.tools.repo_analysis import (
    analyze_repo,
    authorship_phrase,
    complexity_band,
    estimate_lines,
    significant_languages,
)

API_BASE = "https://api.github.com"

REQUIREMENTS = "langgraph>=0.2\nfastapi>=0.115\ntenacity\n"
PACKAGE_JSON = '{"dependencies": {"react": "^19.0.0"}}'

TREE = [
    {"path": "src", "type": "tree"},
    {"path": "src/agents", "type": "tree"},
    {"path": "src/agents/graph.py", "type": "blob", "size": 9000, "sha": "a1"},
    {"path": "src/main.py", "type": "blob", "size": 3000, "sha": "a2"},
    {"path": "frontend/src/App.tsx", "type": "blob", "size": 2000, "sha": "a3"},
    {"path": "frontend", "type": "tree"},
    {"path": "tests", "type": "tree"},
    {"path": "tests/test_graph.py", "type": "blob", "size": 1500, "sha": "a4"},
    {"path": "requirements.txt", "type": "blob", "size": 120, "sha": "m1"},
    {"path": "frontend/package.json", "type": "blob", "size": 300, "sha": "m2"},
    {"path": "Dockerfile", "type": "blob", "size": 400, "sha": "m3"},
    {"path": "docker-compose.yml", "type": "blob", "size": 200, "sha": "m4"},
    {"path": ".github/workflows/ci.yml", "type": "blob", "size": 500, "sha": "m5"},
    {"path": "deploy/k8s/api.yaml", "type": "blob", "size": 300, "sha": "m6"},
    {"path": "infra/main.tf", "type": "blob", "size": 700, "sha": "m7"},
    {"path": "README.md", "type": "blob", "size": 4000, "sha": "d1"},
    # Vendored: present in the tree, absent from every count.
    {"path": "node_modules", "type": "tree"},
    {"path": "node_modules/left-pad/index.js", "type": "blob", "size": 999999, "sha": "v1"},
    {"path": "frontend/dist/bundle.min.js", "type": "blob", "size": 888888, "sha": "v2"},
]

BLOBS = {
    "m1": REQUIREMENTS,
    "m2": PACKAGE_JSON,
    "m3": "FROM python:3.11-slim\n",
    "m4": "services:\n  db:\n    image: postgres:16\n",
    "m5": "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n",
}

LANGUAGES = {"Python": 300_000, "TypeScript": 60_000, "Markdown": 400_000}


def _blob(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "content": base64.b64encode(content.encode()).decode(),
            "encoding": "base64",
        },
    )


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/repos/alice/svc/git/trees/main":
        assert request.url.params.get("recursive") == "1"
        return httpx.Response(200, json={"tree": TREE, "truncated": False})
    if path.startswith("/repos/alice/svc/git/blobs/"):
        sha = path.rsplit("/", 1)[-1]
        if sha in BLOBS:
            return _blob(BLOBS[sha])
        return httpx.Response(404, json={})
    if path == "/repos/alice/svc/contributors":
        return httpx.Response(
            200,
            json=[
                {"login": "alice", "contributions": 900},
                {"login": "bob", "contributions": 300},
                {"login": "carol", "contributions": 50},
            ],
        )
    if path == "/repos/alice/svc/releases":
        return httpx.Response(
            200,
            json=[{"tag_name": "v1.4"}],
            headers={
                "Link": f'<{API_BASE}/repos/alice/svc/releases?per_page=1&page=12>; rel="last"'
            },
        )
    raise AssertionError(f"unexpected request: {path}")


def _client(handler=_handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), base_url=API_BASE)


@pytest.fixture(autouse=True)
def _standard_depth(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_ANALYZE_DEPTH", "standard")
    monkeypatch.setattr(config, "GITHUB_MAX_MANIFESTS_PER_REPO", 4)
    monkeypatch.setattr(config, "GITHUB_LOC_MODE", "estimate")


def _analyze(client=None, repo=None):
    return analyze_repo(
        client or _client(),
        "alice/svc",
        repo if repo is not None else {"default_branch": "main"},
        "alice",
        LANGUAGES,
    )


# ------------------------------------------------------------- tree signals


def test_tree_counts_exclude_vendored_and_non_source_files():
    analysis = _analyze()

    # graph.py, main.py, App.tsx, test_graph.py, main.tf — README.md, the
    # workflow YAML and everything under node_modules/ and dist/ do not count.
    assert analysis.source_files == 5
    assert analysis.source_bytes == 9000 + 3000 + 2000 + 1500 + 700
    assert analysis.test_files == 1
    assert analysis.directories == 4  # src, src/agents, frontend, tests
    assert analysis.max_depth == 3  # frontend/src/App.tsx


def test_practices_come_from_paths_alone():
    analysis = _analyze()

    # Document order, i.e. the order the paths appear in the tree, with
    # "Automated tests" appended once test files have been counted.
    assert analysis.practices == [
        "Docker",
        "docker-compose",
        "GitHub Actions CI",
        "Kubernetes",
        "Terraform",
        "Automated tests",
    ]


def test_manifests_are_parsed_in_priority_order_within_the_blob_budget():
    analysis = _analyze()

    # Language manifests first (root before nested), then Dockerfile, then
    # compose — the CI workflow loses to the budget of 4.
    assert analysis.manifest_files == [
        "requirements.txt",
        "frontend/package.json",
        "Dockerfile",
        "docker-compose.yml",
    ]
    assert [t.name for t in analysis.tech] == [
        "LangGraph",
        "FastAPI",
        "React",
        "Python",
        "PostgreSQL",
    ]
    assert analysis.unmapped == ["tenacity"]


def test_manifest_budget_is_configurable(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_MAX_MANIFESTS_PER_REPO", 1)

    analysis = _analyze()

    assert analysis.manifest_files == ["requirements.txt"]


def test_runtime_files_do_not_contribute_unmapped_noise():
    """A repo's own image name or a `uses: actions/checkout` is not a dependency."""
    tree = [
        {"path": "docker-compose.yml", "type": "blob", "size": 100, "sha": "c1"},
        {"path": ".github/workflows/ci.yml", "type": "blob", "size": 100, "sha": "c2"},
    ]
    blobs = {
        "c1": "services:\n  api:\n    image: my-own-service:latest\n",
        "c2": "jobs:\n  b:\n    steps:\n      - uses: actions/checkout@v4\n",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/git/trees/main"):
            return httpx.Response(200, json={"tree": tree, "truncated": False})
        return _blob(blobs[request.url.path.rsplit("/", 1)[-1]])

    analysis = _analyze(client=_client(handler))

    assert analysis.unmapped == []


# --------------------------------------------------------------- degrading


def test_rate_limited_tree_returns_none_so_the_repo_renders_as_before():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "rate limit exceeded"})

    assert _analyze(client=_client(handler)) is None


def test_truncated_tree_keeps_what_it_has_and_records_why():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/git/trees/main"):
            return httpx.Response(200, json={"tree": TREE, "truncated": True})
        return _handler(request)

    analysis = _analyze(client=_client(handler))

    assert analysis.source_files == 5
    assert "too large" in analysis.degraded_reason


def test_failed_blob_fetch_degrades_only_that_manifest():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/git/blobs/m1"):
            return httpx.Response(403, json={})
        return _handler(request)

    analysis = _analyze(client=_client(handler))

    assert "requirements.txt" not in analysis.manifest_files
    assert [t.name for t in analysis.tech] == ["React", "Python", "PostgreSQL"]
    assert analysis.degraded_reason == "manifest fetch failed"


def test_missing_default_branch_falls_back_to_no_analysis():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    assert _analyze(client=_client(handler), repo={"default_branch": "trunk"}) is None


# --------------------------------------------------------- depth = deep


def test_standard_depth_never_calls_contributors_or_releases():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return _handler(request)

    analysis = _analyze(client=_client(handler))

    assert not any(p.endswith(("/contributors", "/releases")) for p in seen)
    assert analysis.contributor_count is None
    assert analysis.commit_count is None
    assert analysis.releases is None


def test_deep_depth_collects_contributors_commit_share_and_releases(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_ANALYZE_DEPTH", "deep")

    analysis = _analyze()

    assert analysis.contributor_count == 3
    assert analysis.commit_count == 1250
    assert analysis.user_commit_count == 900
    assert analysis.releases == 12  # from the Link rel="last" page number


def test_deep_depth_degrades_when_contributors_is_rate_limited(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_ANALYZE_DEPTH", "deep")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contributors"):
            return httpx.Response(403, json={})
        return _handler(request)

    analysis = _analyze(client=_client(handler))

    assert analysis.contributor_count is None
    assert analysis.releases == 12  # the other signal is unaffected


# ------------------------------------------------------- derived figures


def test_estimated_lines_skip_data_languages_and_round_to_two_figures():
    # 300000/30 + 60000/32 = 10000 + 1875 = 11875 -> 12000. Markdown excluded.
    assert estimate_lines(LANGUAGES) == 12000
    assert estimate_lines({"Markdown": 900_000}) is None
    assert estimate_lines({}) is None


def test_loc_mode_off_omits_the_estimate(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_LOC_MODE", "off")
    assert estimate_lines(LANGUAGES) is None


def test_significant_languages_uses_a_five_percent_share():
    assert significant_languages({"Python": 970, "Shell": 30}) == ["Python"]
    assert significant_languages({"Python": 950, "Shell": 50}) == ["Python", "Shell"]


@pytest.mark.parametrize(
    "files,languages,practices,commits,contributors,expected",
    [
        (5, {"Python": 100}, [], None, None, "small"),
        (40, {"Python": 100}, ["Docker"], 60, 1, "moderate"),
        (
            200,
            {"Python": 500, "Go": 500},
            ["Docker", "GitHub Actions CI", "Automated tests"],
            400,
            3,
            "substantial",
        ),
        (
            900,
            {"Python": 300, "Go": 300, "C++": 300, "Rust": 300},
            ["a", "b", "c", "d", "e"],
            2000,
            9,
            "large",
        ),
    ],
)
def test_complexity_band_is_a_deterministic_sum_of_five_signals(
    files, languages, practices, commits, contributors, expected
):
    assert (
        complexity_band(files, languages, practices, commits, contributors) == expected
    )


def test_uncollected_signals_score_zero_rather_than_guessing():
    """A rate-limited run must under-band, not invent commit and author counts."""
    with_signals = complexity_band(200, {"Python": 1}, ["CI"], 400, 4)
    without = complexity_band(200, {"Python": 1}, ["CI"], None, None)

    assert with_signals == "substantial"
    assert without == "moderate"


@pytest.mark.parametrize(
    "contributors,commits,mine,expected",
    [
        (1, 40, 40, "sole author"),
        (5, 1000, 900, "primary author"),
        (5, 1000, 300, "major contributor"),
        (12, 3000, 40, "contributor"),
        (5, None, None, None),
    ],
)
def test_authorship_phrase_maps_share_to_the_words_tailoring_may_use(
    contributors, commits, mine, expected
):
    assert authorship_phrase(contributors, commits, mine) == expected


def test_call_budget_per_repo_stays_within_the_documented_ceiling():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _handler(request)

    _analyze(client=_client(handler))

    # 1 tree + 4 manifest blobs = 5 in `standard` depth.
    assert len(calls) == 5
