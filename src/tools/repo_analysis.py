"""Repository depth analysis — the networked half of Phase 10 (PLAN.md §10.b).

``tech_manifest.py`` turns manifest *text* into declared technologies; this
module is what goes and gets that text, plus the size and complexity signals a
job description is written in. It lives apart from ``github_client.py`` so that
module does not grow a second responsibility: here are the extra HTTP calls and
the deterministic scoring, there is the document rendering.

**One recursive tree call is the primitive.**
``GET /repos/{full}/git/trees/{branch}?recursive=1`` returns, in a single
request, every path in the repository with per-blob sizes and blob SHAs. From
that one response come: which manifests exist (so blobs are fetched only for
files that are actually there), the source-file count, total bytes, directory
count, maximum path depth, test-file count, and the presence of CI / container /
IaC / build files. Probing ``/contents/{path}`` per candidate manifest would
cost one call per guess and return less.

Three properties are deliberate:

*Analysis is for owned and organization repos only.* A stack profile describes
*the project*; for a repo the user does not own, the project is someone else's
and their contribution is the merged PRs already rendered. ``_render_external``
in ``github_client.py`` is untouched by this module.

*Every derived value keeps its uncertainty.* Line counts are estimated from
language byte counts and are rounded to two significant figures, because a
spuriously precise "13,412 lines" invites a CV bullet asserting more than the
method supports. The complexity band is a deterministic Python computation over
five counted signals, never an LLM judgement, and the caller renders it with
those counts beside it.

*Degrade, never fail.* Following the existing ``_keep_contributed`` discipline,
any non-200 (rate limit, private branch, gone) returns ``None`` or drops the
one signal it covers; a ``truncated`` tree keeps what the partial tree
supports and records why. GitHub ingestion must never fail because the
enrichment failed.

Call budget per analysed repo: 1 (tree) + ≤``GITHUB_MAX_MANIFESTS_PER_REPO``
(blobs) in ``standard`` depth, plus 2 (contributors, releases) in ``deep``.
"""

import base64
import logging
import re
from dataclasses import dataclass, field

import httpx

from src import config
from src.tools.tech_manifest import (
    UNKNOWN,
    DeclaredTech,
    is_manifest,
    parse_manifest,
    split_declared,
)

logger = logging.getLogger(__name__)

# Extensions counted as source. Deliberately code-only: data, docs and lock
# files are not what "214 source files" should mean.
SOURCE_EXTENSIONS = frozenset(
    {
        "bash", "c", "cc", "cjs", "clj", "cpp", "cs", "css", "cu", "cuh", "cxx",
        "dart", "ex", "exs", "f90", "go", "h", "hpp", "hs", "html", "hxx",
        "java", "jl", "js", "jsx", "kt", "kts", "lua", "m", "mjs", "mm", "php",
        "pl", "proto", "ps1", "py", "pyx", "r", "rb", "rs", "scala", "scss",
        "sh", "sql", "svelte", "swift", "tf", "ts", "tsx", "vue", "zsh",
    }
)

# Paths that are somebody else's code checked into the repo. Counting them
# would inflate every "size" claim the extractor is allowed to make.
VENDORED_SEGMENTS = frozenset(
    {
        ".venv",
        "bower_components",
        "build",
        "dist",
        "node_modules",
        "site-packages",
        "third_party",
        "thirdparty",
        "vendor",
    }
)

# Bytes per line, per language, for the estimated line count (PLAN.md §10.b).
LINE_DIVISORS = {
    "C": 25,
    "C#": 33,
    "C++": 26,
    "CSS": 28,
    "Go": 28,
    "Java": 33,
    "JavaScript": 30,
    "Kotlin": 32,
    "PHP": 30,
    "Python": 30,
    "Ruby": 26,
    "Rust": 30,
    "Scala": 32,
    "Shell": 25,
    "Swift": 30,
    "TypeScript": 32,
}
DEFAULT_LINE_DIVISOR = 30

# Byte counts here are data, not code — and a notebook embeds base64 output
# images that inflate the figure by an order of magnitude.
NON_CODE_LANGUAGES = frozenset(
    {
        "CSV",
        "HTML",
        "Jupyter Notebook",
        "JSON",
        "Markdown",
        "SVG",
        "TeX",
        "Text",
        "XML",
        "YAML",
    }
)

MAX_BLOB_BYTES = 512_000  # a manifest larger than this is not a manifest
_TEST_PATH_SEGMENTS = frozenset({"test", "tests", "spec", "specs", "__tests__"})
_LAST_PAGE_RE = re.compile(r'[?&]page=(\d+)[^>]*>;\s*rel="last"')


@dataclass(frozen=True)
class RepoAnalysis:
    """Everything Phase 10 learned about one repository, with its evidence.

    Every field is either a counted fact or ``None`` when it could not be
    collected — never a zero standing in for "unknown", because the renderer
    omits absent lines and the extractor would read a rendered ``0`` as a fact.

    Attributes:
        tech: Recognised declared technologies, deduplicated by canonical name.
        unmapped: Declared dependencies with no alias-table entry, kept verbatim.
        manifest_files: Paths of the manifests actually parsed — the evidence
            for the "Declared technologies (from …)" line.
        source_bytes: Total bytes of non-vendored source files.
        source_files: Count of those files.
        directories: Non-vendored directory count.
        max_depth: Deepest path, in segments.
        test_files: Count of files that look like tests.
        practices: Distinct engineering practices evidenced by the tree.
        estimated_lines: Estimate from language byte counts, rounded to two
            significant figures; ``None`` when estimation is off or impossible.
        language_bytes: The exact ``/languages`` payload, carried for rendering.
        commit_count: Total commits (sum over the contributors endpoint, deep
            depth only, capped at the first 100 contributors).
        contributor_count: Contributors (deep depth only).
        user_commit_count: Commits by the ingested user (deep depth only).
        releases: Published releases (deep depth only).
        complexity_band: ``small`` | ``moderate`` | ``substantial`` | ``large``.
        degraded_reason: Why the analysis is partial, if it is. The renderer
            qualifies the band when set.
    """

    tech: list[DeclaredTech] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    manifest_files: list[str] = field(default_factory=list)
    source_bytes: int = 0
    source_files: int = 0
    directories: int = 0
    max_depth: int = 0
    test_files: int = 0
    practices: list[str] = field(default_factory=list)
    estimated_lines: int | None = None
    language_bytes: dict[str, int] = field(default_factory=dict)
    commit_count: int | None = None
    contributor_count: int | None = None
    user_commit_count: int | None = None
    releases: int | None = None
    complexity_band: str = "small"
    degraded_reason: str | None = None


def _worth_keeping(tech: DeclaredTech) -> bool:
    """Drop *unrecognised* tokens from runtime files, keep everything else.

    A Dockerfile's own base image, a compose service pointing at the repo's own
    build, and `uses: actions/checkout` are literal declarations but not
    technologies, and rendering them under "Other declared dependencies" would
    spend the extractor's attention on noise. Recognised entries from those same
    files (``postgres``, ``redis``, ``docker/build-push-action``) are real facts
    and are kept.
    """
    if tech.category != UNKNOWN:
        return True
    path = tech.source_file.lower()
    name = path.rsplit("/", 1)[-1]
    return not (
        path.startswith(".github/workflows/")
        or name.startswith("dockerfile")
        or name.startswith("docker-compose")
    )


def analyze_repo(
    client: httpx.Client,
    full_name: str,
    repo: dict,
    username: str,
    language_bytes: dict[str, int],
) -> RepoAnalysis | None:
    """Collect declared stack, scale and complexity for one repository.

    Args:
        client: httpx client bound to the GitHub API (shared with the caller,
            so it carries the same per-request token).
        full_name: ``owner/name``.
        repo: The repo payload, read for ``default_branch``.
        username: The ingested user, whose commit share separates "sole author"
            from "one of twelve".
        language_bytes: Exact ``/languages`` bytes, already fetched by the
            caller — reused here at zero extra call cost.

    Returns:
        A :class:`RepoAnalysis`, or ``None`` when the tree could not be read at
        all (rate limit, empty repo, missing branch) and the repo should render
        exactly as it did before Phase 10.
    """
    branch = repo.get("default_branch") or "main"
    tree, degraded_reason = _fetch_tree(client, full_name, branch)
    if tree is None:
        return None

    counts = _walk_tree(tree)
    manifests = _select_manifests(counts["manifests"])
    techs: list[DeclaredTech] = []
    parsed_files: list[str] = []
    for path, sha in manifests:
        content = _fetch_blob(client, full_name, sha)
        if content is None:
            degraded_reason = degraded_reason or "manifest fetch failed"
            continue
        found = [t for t in parse_manifest(path, content) if _worth_keeping(t)]
        if found:
            techs.extend(found)
            # Only files that actually contributed a technology are cited as
            # the source of the rendered list — "(from …)" is evidence, so it
            # must not name a workflow whose every token was discarded.
            parsed_files.append(path)
    mapped, unmapped = split_declared(techs)

    contributor_count = commit_count = user_commit_count = releases = None
    if config.GITHUB_ANALYZE_DEPTH == "deep":
        contributor_count, commit_count, user_commit_count = _fetch_contributors(
            client, full_name, username
        )
        releases = _fetch_release_count(client, full_name)

    practices = counts["practices"]
    if counts["test_files"]:
        practices.append("Automated tests")

    analysis = RepoAnalysis(
        tech=mapped,
        unmapped=unmapped,
        manifest_files=parsed_files,
        source_bytes=counts["source_bytes"],
        source_files=counts["source_files"],
        directories=counts["directories"],
        max_depth=counts["max_depth"],
        test_files=counts["test_files"],
        practices=practices,
        estimated_lines=estimate_lines(language_bytes),
        language_bytes=language_bytes,
        commit_count=commit_count,
        contributor_count=contributor_count,
        user_commit_count=user_commit_count,
        releases=releases,
        complexity_band=complexity_band(
            source_files=counts["source_files"],
            language_bytes=language_bytes,
            practices=practices,
            commit_count=commit_count,
            contributor_count=contributor_count,
        ),
        degraded_reason=degraded_reason,
    )
    logger.debug(
        "github[%s]: analysis files=%d bytes=%d practices=%s tech=%s band=%s%s",
        full_name,
        analysis.source_files,
        analysis.source_bytes,
        analysis.practices,
        [t.name for t in analysis.tech],
        analysis.complexity_band,
        f" (degraded: {analysis.degraded_reason})" if analysis.degraded_reason else "",
    )
    return analysis


# --------------------------------------------------------------------------
# The single tree call and what is counted from it
# --------------------------------------------------------------------------
def _fetch_tree(
    client: httpx.Client, full_name: str, branch: str
) -> tuple[list[dict] | None, str | None]:
    """Fetch the recursive tree for ``branch``.

    Returns:
        ``(entries, degraded_reason)``. ``entries`` is ``None`` when the call
        failed and the whole analysis should be abandoned; ``degraded_reason``
        is set when GitHub truncated the tree (very large repos), in which case
        the partial tree is still used for what it supports.
    """
    try:
        resp = client.get(
            f"/repos/{full_name}/git/trees/{branch}", params={"recursive": "1"}
        )
    except httpx.HTTPError as exc:  # pragma: no cover - network-only path
        logger.warning("github[%s]: tree fetch failed (%s)", full_name, exc)
        return None, None
    if resp.status_code in (403, 429):
        logger.warning(
            "github[%s]: tree returned %s (rate limited) — repository analysis "
            "skipped, rendering falls back to metadata only",
            full_name,
            resp.status_code,
        )
        return None, None
    if resp.status_code != 200:
        # 404 = empty repo or a default branch we cannot see. Not an error.
        logger.debug("github[%s]: tree returned %s", full_name, resp.status_code)
        return None, None
    payload = resp.json()
    entries = payload.get("tree") or []
    reason = None
    if payload.get("truncated"):
        reason = "the repository tree was too large for GitHub to return in full"
        logger.warning(
            "github[%s]: tree truncated — counts are lower bounds", full_name
        )
    return entries, reason


def _is_vendored(path: str) -> bool:
    """Report whether a path is third-party or generated code."""
    segments = path.split("/")
    if any(segment in VENDORED_SEGMENTS for segment in segments[:-1]):
        return True
    return ".min." in segments[-1]


def _is_test(path: str) -> bool:
    """Report whether a path looks like a test file."""
    segments = path.lower().split("/")
    if any(segment in _TEST_PATH_SEGMENTS for segment in segments[:-1]):
        return True
    name = segments[-1]
    return (
        name.startswith("test_")
        or ".spec." in name
        or "_test." in name
        or name.endswith((".test.js", ".test.ts", ".test.tsx", ".test.jsx"))
    )


def _practice_for(path: str) -> str | None:
    """Map one path to the engineering practice it evidences, if any.

    Kubernetes is inferred from path convention (``k8s/``, ``charts/``,
    ``helm/``) rather than from a ``kind:`` key, because the tree call gives
    paths and sizes but no file contents, and fetching every YAML to look
    inside is exactly the per-file cost this phase refuses to pay.
    """
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    segments = lowered.split("/")
    if lowered.startswith(".github/workflows/"):
        return "GitHub Actions CI"
    if name.startswith("docker-compose") and name.endswith((".yml", ".yaml")):
        return "docker-compose"
    if name == "dockerfile" or name.startswith("dockerfile."):
        return "Docker"
    if name.endswith(".tf"):
        return "Terraform"
    if name.endswith((".yml", ".yaml")) and any(
        segment in ("k8s", "kubernetes", "charts", "helm") for segment in segments[:-1]
    ):
        return "Kubernetes"
    if name == "makefile" or name == "gnumakefile":
        return "Make"
    if name == "cmakelists.txt":
        return "CMake"
    if name == ".pre-commit-config.yaml":
        return "pre-commit"
    if name in (".gitlab-ci.yml", "jenkinsfile", "azure-pipelines.yml"):
        return "CI pipeline"
    return None


def _walk_tree(entries: list[dict]) -> dict:
    """Count source, structure, test and practice signals from a git tree."""
    source_bytes = source_files = directories = max_depth = test_files = 0
    practices: list[str] = []
    manifests: list[tuple[str, str]] = []
    for entry in entries:
        path = entry.get("path") or ""
        if not path:
            continue
        vendored = _is_vendored(path)
        if entry.get("type") == "tree":
            if not vendored and path.split("/")[-1] not in VENDORED_SEGMENTS:
                directories += 1
            continue
        if entry.get("type") != "blob" or vendored:
            continue
        practice = _practice_for(path)
        if practice and practice not in practices:
            practices.append(practice)
        if is_manifest(path) and (entry.get("size") or 0) <= MAX_BLOB_BYTES:
            manifests.append((path, entry.get("sha") or ""))
        extension = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if extension not in SOURCE_EXTENSIONS:
            continue
        source_files += 1
        source_bytes += entry.get("size") or 0
        max_depth = max(max_depth, len(path.split("/")))
        if _is_test(path):
            test_files += 1
    return {
        "source_bytes": source_bytes,
        "source_files": source_files,
        "directories": directories,
        "max_depth": max_depth,
        "test_files": test_files,
        "practices": practices,
        "manifests": manifests,
    }


# Language manifest first (it names the stack), then the runtime files, which
# mostly repeat what the language manifest already said.
_MANIFEST_PRIORITY = (
    (lambda name: name in ("dockerfile",) or name.startswith("dockerfile."), 1),
    (lambda name: name.startswith("docker-compose"), 2),
)


def _manifest_rank(path: str) -> tuple[int, int, str]:
    """Sort key implementing the priority order of PLAN.md §10.b step 2."""
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    if lowered.startswith(".github/workflows/"):
        klass = 3
    else:
        klass = 0
        for predicate, value in _MANIFEST_PRIORITY:
            if predicate(name):
                klass = value
                break
    # Shallower wins within a class: the root pyproject.toml describes the
    # project, the one in examples/ describes an example.
    return (klass, lowered.count("/"), lowered)


def _select_manifests(manifests: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Rank manifests by priority and cap them at the per-repo blob budget."""
    ranked = sorted(manifests, key=lambda item: _manifest_rank(item[0]))
    capped = ranked[: max(0, config.GITHUB_MAX_MANIFESTS_PER_REPO)]
    if len(ranked) > len(capped):
        logger.debug(
            "github: %d manifests found, %d fetched (GITHUB_MAX_MANIFESTS_PER_REPO)",
            len(ranked),
            len(capped),
        )
    return capped


def _fetch_blob(client: httpx.Client, full_name: str, sha: str) -> str | None:
    """Fetch and decode one blob; ``None`` on any failure (caller degrades)."""
    if not sha:
        return None
    try:
        resp = client.get(f"/repos/{full_name}/git/blobs/{sha}")
    except httpx.HTTPError as exc:  # pragma: no cover - network-only path
        logger.warning("github[%s]: blob fetch failed (%s)", full_name, exc)
        return None
    if resp.status_code != 200:
        logger.warning(
            "github[%s]: blob %s returned %s", full_name, sha[:7], resp.status_code
        )
        return None
    payload = resp.json()
    content = payload.get("content") or ""
    if payload.get("encoding") == "base64":
        try:
            return base64.b64decode(content).decode("utf-8", errors="replace")
        except (ValueError, TypeError):
            return None
    return content


# --------------------------------------------------------------------------
# Deep-depth calls
# --------------------------------------------------------------------------
def _fetch_contributors(
    client: httpx.Client, full_name: str, username: str
) -> tuple[int | None, int | None, int | None]:
    """Contributor count, total commits and the user's own share.

    One call answers "sole author" vs "one of twelve", which is the difference
    between a CV that may say "led" and one that may not. The endpoint returns
    at most 100 contributors, so on a very large project both counts are lower
    bounds — which is the safe direction for a claim about one's own share.

    Returns:
        ``(contributor_count, commit_count, user_commit_count)``, any of them
        ``None`` when the call failed.
    """
    try:
        resp = client.get(
            f"/repos/{full_name}/contributors",
            params={"per_page": 100, "anon": "false"},
        )
    except httpx.HTTPError as exc:  # pragma: no cover - network-only path
        logger.warning("github[%s]: contributors failed (%s)", full_name, exc)
        return None, None, None
    if resp.status_code != 200:
        logger.warning(
            "github[%s]: contributors returned %s — authorship line omitted",
            full_name,
            resp.status_code,
        )
        return None, None, None
    contributors = resp.json()
    if not isinstance(contributors, list) or not contributors:
        return None, None, None
    total = sum(c.get("contributions") or 0 for c in contributors)
    mine = next(
        (
            c.get("contributions") or 0
            for c in contributors
            if (c.get("login") or "").lower() == username.lower()
        ),
        None,
    )
    return len(contributors), total, mine


def _fetch_release_count(client: httpx.Client, full_name: str) -> int | None:
    """Published releases, read from the ``Link`` header's last-page number."""
    try:
        resp = client.get(f"/repos/{full_name}/releases", params={"per_page": 1})
    except httpx.HTTPError as exc:  # pragma: no cover - network-only path
        logger.warning("github[%s]: releases failed (%s)", full_name, exc)
        return None
    if resp.status_code != 200:
        logger.debug("github[%s]: releases returned %s", full_name, resp.status_code)
        return None
    match = _LAST_PAGE_RE.search(resp.headers.get("Link", ""))
    if match:
        # per_page=1, so the last page number *is* the release count.
        return int(match.group(1))
    payload = resp.json()
    return len(payload) if isinstance(payload, list) else None


# --------------------------------------------------------------------------
# Derived figures
# --------------------------------------------------------------------------
def estimate_lines(language_bytes: dict[str, int]) -> int | None:
    """Estimate lines of code from exact language byte counts.

    Data languages are excluded (their bytes are not code, and a notebook's
    embedded base64 output would inflate the figure by an order of magnitude),
    and the result is rounded to two significant figures — the method does not
    support more precision than that, and a rendered "13,412 lines" would
    invite a CV bullet that claims it does.

    Args:
        language_bytes: The ``/languages`` payload, ``{language: bytes}``.

    Returns:
        The rounded estimate, or ``None`` when ``GITHUB_LOC_MODE`` is ``off``
        or nothing countable was found.
    """
    if config.GITHUB_LOC_MODE == "off" or not language_bytes:
        return None
    total = 0.0
    for language, byte_count in language_bytes.items():
        if language in NON_CODE_LANGUAGES:
            continue
        total += byte_count / LINE_DIVISORS.get(language, DEFAULT_LINE_DIVISOR)
    lines = int(total)
    return _round_2sf(lines) if lines else None


def _round_2sf(value: int) -> int:
    """Round to two significant figures (1,341 -> 1,300)."""
    if value < 100:
        return value
    factor = 10 ** (len(str(value)) - 2)
    return int(round(value / factor) * factor)


def significant_languages(language_bytes: dict[str, int], share: float = 0.05) -> list[str]:
    """Languages holding at least ``share`` of the repository's bytes."""
    total = sum(language_bytes.values())
    if not total:
        return []
    return [
        language
        for language, byte_count in language_bytes.items()
        if byte_count / total >= share
    ]


def _band(value: int, thresholds: tuple[int, ...]) -> int:
    """Score a count against ascending thresholds (0 below the first)."""
    score = 0
    for threshold in thresholds:
        if value >= threshold:
            score += 1
    return score


def complexity_band(
    source_files: int,
    language_bytes: dict[str, int],
    practices: list[str],
    commit_count: int | None,
    contributor_count: int | None,
) -> str:
    """Band a repository's complexity from five counted signals.

    Deterministic Python, never an LLM judgement, so the caller can render the
    band above the very counts that produced it and every claim written from it
    stays citable. Signals that could not be collected score 0, and the caller
    qualifies the rendered band with "(from the signals available)" so a
    rate-limited run does not silently under-sell a repository.

    Args:
        source_files: Non-vendored source-file count.
        language_bytes: The ``/languages`` payload.
        practices: Distinct engineering practices found in the tree.
        commit_count: Total commits, or ``None`` if not collected.
        contributor_count: Contributors, or ``None`` if not collected.

    Returns:
        ``"small"``, ``"moderate"``, ``"substantial"`` or ``"large"``.
    """
    score = _band(source_files, (30, 150, 600))
    score += _band(len(significant_languages(language_bytes)), (2, 4))
    score += _band(len(practices), (1, 3, 5))
    score += _band(commit_count or 0, (50, 300, 1500))
    score += _band(contributor_count or 0, (2, 5))
    if score <= 2:
        return "small"
    if score <= 5:
        return "moderate"
    if score <= 9:
        return "substantial"
    return "large"


def authorship_phrase(
    contributor_count: int | None,
    commit_count: int | None,
    user_commit_count: int | None,
) -> str | None:
    """Phrase the user's authorship share (PLAN.md §10.d).

    These are the exact words the tailoring model needs so that it writes "led"
    only where "led" is supported: ``sole author`` (one contributor),
    ``primary author`` (more than half the commits), ``major contributor``
    (more than a fifth), ``contributor`` otherwise.

    Returns:
        The phrase, or ``None`` when there is no evidence to phrase.
    """
    if contributor_count == 1:
        return "sole author"
    if not commit_count or user_commit_count is None:
        return None
    share = user_commit_count / commit_count
    if share > 0.5:
        return "primary author"
    if share > 0.2:
        return "major contributor"
    return "contributor"
