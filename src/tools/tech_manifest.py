"""Declared-technology parsing for repository manifests (PLAN.md Phase 10.a).

GitHub's ``/languages`` endpoint reports *languages*, never *stacks*: a
LangGraph agent service and a Django CMS are both "Python, 100%". The stack a
repository really uses is declared, literally, in files the repository already
contains — ``requirements.txt``, ``pyproject.toml``, ``package.json``,
``pom.xml``, ``go.mod``, ``CMakeLists.txt``, ``Makefile`` — and a job
description asking for "LangChain", "agentic" or "FastAPI" can only be matched
from those.

This module is the **pure, offline half** of that work: it takes file *contents*
as strings and returns structured results. There is no network access and no
``httpx`` import here — the networked half (tree walk, blob fetch, scoring)
lives in ``src/tools/repo_analysis.py`` (Phase 10.b).

Two rules govern everything below:

*Parsing is best effort and must never raise.* A malformed ``pyproject.toml``
returns ``[]`` with a DEBUG log; it must not kill someone's whole ingest.

*A dependency with no alias-table entry is kept, not dropped.* It comes back
with ``category == UNKNOWN`` and its normalised name, so a niche but
JD-relevant library still reaches the extractor as a literal declared fact
(rendered under "Other declared dependencies" by Phase 10.c). The ``domains``
attached to mapped entries are the only inferential output of this module, and
downstream rendering must only ever show them **together with the dependencies
that implied them**.
"""

import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import yaml

logger = logging.getLogger(__name__)

# Categories mirror the ``kind`` values of ``Skill`` in src/models/schemas.py,
# plus UNKNOWN for a dependency the alias table does not know.
LANGUAGE = "language"
FRAMEWORK = "framework"
DOMAIN = "domain"
TOOL = "tool"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class DeclaredTech:
    """One technology a repository declares in one of its manifest files.

    Attributes:
        name: Canonical display name, e.g. ``"LangGraph"``. For a dependency
            with no alias-table entry this is the normalised dependency token.
        raw: The dependency token exactly as declared, e.g. ``"langgraph>=0.2"``
            — the evidence that licenses the claim.
        category: ``"language"``, ``"framework"``, ``"domain"``, ``"tool"`` or
            ``"unknown"`` (no alias-table entry).
        source_file: Path of the manifest it was declared in, as passed to
            :func:`parse_manifest`, e.g. ``"requirements.txt"``.
        domains: Problem domains implied by this dependency, e.g.
            ``("Agentic AI", "LLM applications")``. Inferential — render only
            alongside ``raw``.
    """

    name: str
    raw: str
    category: str
    source_file: str
    domains: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# The alias table.
#
# Plain data, alphabetised, one line per entry — this is the part expected to
# grow, so keep it boring. Keys are matched against the *normalised*
# dependency name (lowercase, ``_`` -> ``-``, extras and version specifiers
# stripped). A key ending in ``*`` is an explicit prefix wildcard; there is no
# other fuzzy matching. Values are (display name, category, domains).
# --------------------------------------------------------------------------
_ALIASES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "@aws-sdk/*": ("AWS SDK", TOOL, ("Cloud (AWS)",)),
    "alembic": ("SQLAlchemy", FRAMEWORK, ("Databases",)),
    "anthropic": ("Claude API", FRAMEWORK, ("LLM applications",)),
    "apache-airflow": ("Apache Airflow", TOOL, ("Data engineering",)),
    "aws-sdk-*": ("AWS SDK", TOOL, ("Cloud (AWS)",)),
    "boost": ("Boost", FRAMEWORK, ("C++ systems programming",)),
    "boost-*": ("Boost", FRAMEWORK, ("C++ systems programming",)),
    "boto3": ("AWS SDK", TOOL, ("Cloud (AWS)",)),
    "celery": ("Celery", FRAMEWORK, ("Async services",)),
    "chromadb": ("Chroma", TOOL, ("Vector search", "RAG")),
    "clickhouse": ("ClickHouse", TOOL, ("Databases",)),
    "cuda": ("CUDA", FRAMEWORK, ("GPU computing",)),
    "cuda-*": ("CUDA", FRAMEWORK, ("GPU computing",)),
    "cudart": ("CUDA", FRAMEWORK, ("GPU computing",)),
    "django": ("Django", FRAMEWORK, ("Web backends",)),
    "docker": ("Docker", TOOL, ("Containers",)),
    "eigen": ("Eigen", FRAMEWORK, ("Numerical computing",)),
    "eigen3": ("Eigen", FRAMEWORK, ("Numerical computing",)),
    "elasticsearch": ("Elasticsearch", TOOL, ("Search",)),
    "express": ("Express", FRAMEWORK, ("Web backends",)),
    "faiss": ("FAISS", TOOL, ("Vector search", "RAG")),
    "faiss-*": ("FAISS", TOOL, ("Vector search", "RAG")),
    "fastapi": ("FastAPI", FRAMEWORK, ("REST APIs", "Async services")),
    "flask": ("Flask", FRAMEWORK, ("Web backends",)),
    "gin": ("Gin", FRAMEWORK, ("Web backends",)),
    "google-cloud-*": ("Google Cloud SDK", TOOL, ("Cloud (GCP)",)),
    "googletest": ("GoogleTest", TOOL, ("Automated testing",)),
    "grpc": ("gRPC", FRAMEWORK, ("Distributed systems",)),
    "grpcio": ("gRPC", FRAMEWORK, ("Distributed systems",)),
    "gtest": ("GoogleTest", TOOL, ("Automated testing",)),
    "helm": ("Kubernetes", TOOL, ("Container orchestration",)),
    "huggingface-hub": ("Hugging Face Hub", TOOL, ("Deep Learning",)),
    "jest": ("Jest", TOOL, ("Automated testing",)),
    "junit": ("JUnit", TOOL, ("Automated testing",)),
    "junit-*": ("JUnit", TOOL, ("Automated testing",)),
    "kafka": ("Apache Kafka", TOOL, ("Event streaming", "Distributed systems")),
    "keras": ("TensorFlow", FRAMEWORK, ("Deep Learning",)),
    "kubernetes": ("Kubernetes", TOOL, ("Container orchestration",)),
    "langchain": ("LangChain", FRAMEWORK, ("Agentic AI", "LLM applications")),
    "langchain-*": ("LangChain", FRAMEWORK, ("Agentic AI", "LLM applications")),
    "langgraph": ("LangGraph", FRAMEWORK, ("Agentic AI", "LLM applications")),
    "llama-index": ("LlamaIndex", FRAMEWORK, ("RAG", "LLM applications")),
    "mongo": ("MongoDB", TOOL, ("Databases",)),
    "mongodb": ("MongoDB", TOOL, ("Databases",)),
    "mysql": ("MySQL", TOOL, ("Databases",)),
    "next": ("Next.js", FRAMEWORK, ("Frontend",)),
    "nginx": ("NGINX", TOOL, ("Web infrastructure",)),
    "numpy": ("NumPy", FRAMEWORK, ("Data engineering", "Numerical computing")),
    "onnxruntime": ("ONNX Runtime", FRAMEWORK, ("Deep Learning",)),
    "openai": ("OpenAI API", FRAMEWORK, ("LLM applications",)),
    "opencv": ("OpenCV", FRAMEWORK, ("Computer vision",)),
    "opencv-*": ("OpenCV", FRAMEWORK, ("Computer vision",)),
    "pandas": ("pandas", FRAMEWORK, ("Data engineering",)),
    "pgvector": ("pgvector", TOOL, ("Vector search", "RAG")),
    "polars": ("Polars", FRAMEWORK, ("Data engineering",)),
    "postgres": ("PostgreSQL", TOOL, ("Databases",)),
    "postgresql": ("PostgreSQL", TOOL, ("Databases",)),
    "protobuf": ("Protocol Buffers", TOOL, ("Distributed systems",)),
    "psycopg2": ("PostgreSQL", TOOL, ("Databases",)),
    "psycopg2-*": ("PostgreSQL", TOOL, ("Databases",)),
    "pydantic": ("Pydantic", FRAMEWORK, ()),
    "pyspark": ("Apache Spark", FRAMEWORK, ("Data engineering",)),
    "pytest": ("pytest", TOOL, ("Automated testing",)),
    "pytorch-*": ("PyTorch", FRAMEWORK, ("Deep Learning",)),
    "qdrant": ("Qdrant", TOOL, ("Vector search", "RAG")),
    "qdrant-*": ("Qdrant", TOOL, ("Vector search", "RAG")),
    "rabbitmq": ("RabbitMQ", TOOL, ("Event streaming",)),
    "react": ("React", FRAMEWORK, ("Frontend",)),
    "redis": ("Redis", TOOL, ("Caching",)),
    "scikit-learn": ("scikit-learn", FRAMEWORK, ("Machine Learning",)),
    "scipy": ("SciPy", FRAMEWORK, ("Numerical computing",)),
    "spring-boot-*": ("Spring Boot", FRAMEWORK, ("Web backends",)),
    "sqlalchemy": ("SQLAlchemy", FRAMEWORK, ("Databases",)),
    "svelte": ("Svelte", FRAMEWORK, ("Frontend",)),
    "tailwindcss": ("Tailwind CSS", FRAMEWORK, ("Frontend",)),
    "tbb": ("Intel TBB", FRAMEWORK, ("Parallel computing",)),
    "tensorflow": ("TensorFlow", FRAMEWORK, ("Deep Learning",)),
    "tensorflow-*": ("TensorFlow", FRAMEWORK, ("Deep Learning",)),
    "terraform": ("Terraform", TOOL, ("Infrastructure as code",)),
    "torch": ("PyTorch", FRAMEWORK, ("Deep Learning",)),
    "torchvision": ("PyTorch", FRAMEWORK, ("Deep Learning", "Computer vision")),
    "transformers": (
        "Hugging Face Transformers",
        FRAMEWORK,
        ("Deep Learning", "NLP"),
    ),
    "typescript": ("TypeScript", LANGUAGE, ()),
    "uvicorn": ("FastAPI", FRAMEWORK, ("REST APIs", "Async services")),
    "vite": ("Vite", TOOL, ("Frontend",)),
    "vitest": ("Vitest", TOOL, ("Automated testing",)),
    "vue": ("Vue", FRAMEWORK, ("Frontend",)),
    # Base images and CI actions resolve through the same table.
    "golang": ("Go", LANGUAGE, ()),
    "node": ("Node.js", LANGUAGE, ()),
    "openjdk": ("Java", LANGUAGE, ()),
    "python": ("Python", LANGUAGE, ()),
    "rust": ("Rust", LANGUAGE, ()),
    "aws-actions/*": ("AWS SDK", TOOL, ("Cloud (AWS)",)),
    "docker/*": ("Docker", TOOL, ("Containers",)),
    "hashicorp/setup-terraform": ("Terraform", TOOL, ("Infrastructure as code",)),
}

_EXACT_ALIASES = {k: v for k, v in _ALIASES.items() if not k.endswith("*")}
# Longest prefix wins, so ``langchain-*`` beats a hypothetical ``lang*``.
_PREFIX_ALIASES = sorted(
    ((k[:-1], v) for k, v in _ALIASES.items() if k.endswith("*")),
    key=lambda kv: len(kv[0]),
    reverse=True,
)


# --------------------------------------------------------------------------
# Manifest discovery — what Phase 10.b looks for in the recursive tree.
# --------------------------------------------------------------------------
_EXACT_MANIFESTS = frozenset(
    {
        "build.gradle",
        "build.gradle.kts",
        "cargo.toml",
        "cmakelists.txt",
        "composer.json",
        "conanfile.txt",
        "dockerfile",
        "environment.yaml",
        "environment.yml",
        "gemfile",
        "gnumakefile",
        "go.mod",
        "makefile",
        "package.json",
        "pipfile",
        "pom.xml",
        "pyproject.toml",
        "setup.py",
        "vcpkg.json",
    }
)

_REQUIREMENTS_RE = re.compile(r"^requirements[\w.-]*\.txt$")
_COMPOSE_RE = re.compile(r"^docker-compose[\w.-]*\.ya?ml$")
_WORKFLOW_RE = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")


def manifest_filenames() -> frozenset[str]:
    """Return the manifest basenames Phase 10.b looks for in a repository tree.

    Only fixed basenames appear here; the pattern-matched families
    (``requirements*.txt``, ``docker-compose*.yml``,
    ``.github/workflows/*.yml``) are covered by :func:`is_manifest`, which is
    what tree-walking code should actually call.

    Returns:
        Lowercased basenames, e.g. ``"pyproject.toml"``.
    """
    return _EXACT_MANIFESTS


def is_manifest(path: str) -> bool:
    """Report whether a repository path is a manifest this module can parse.

    Args:
        path: Repository-relative path as it appears in a git tree, e.g.
            ``"backend/requirements-dev.txt"``.

    Returns:
        True when :func:`parse_manifest` has a parser for this path.
    """
    return _parser_for(path) is not None


def parse_manifest(filename: str, content: str) -> list[DeclaredTech]:
    """Parse one manifest file into the technologies it declares.

    Never raises: an unreadable or malformed file yields ``[]`` and a DEBUG
    log, because a broken manifest in one repository must not fail an ingest.

    Args:
        filename: Repository-relative path of the manifest — used to pick the
            parser and recorded on every result as ``source_file``.
        content: Full decoded text of the file.

    Returns:
        Declared technologies in declaration order, mapped ones carrying their
        canonical name and domains, unmapped ones carrying ``UNKNOWN`` and
        their normalised token. Exact duplicates are collapsed.
    """
    parser = _parser_for(filename)
    if parser is None:
        return []
    try:
        found = parser(content, filename)
    except Exception:  # noqa: BLE001 - best effort by contract; must not raise
        logger.debug("tech_manifest: %s did not parse", filename, exc_info=True)
        return []
    seen: set[tuple[str, str]] = set()
    out: list[DeclaredTech] = []
    for tech in found:
        key = (tech.name, tech.raw)
        if key not in seen:
            seen.add(key)
            out.append(tech)
    return out


def split_declared(
    techs: list[DeclaredTech],
) -> tuple[list[DeclaredTech], list[str]]:
    """Split parsed results into recognised technologies and unmapped tokens.

    Phase 10.b renders the two halves differently: recognised technologies
    become the "Declared technologies" line (and may imply domains), while
    unmapped tokens become "Other declared dependencies (no known technology
    mapping)".

    Args:
        techs: Results from one or more :func:`parse_manifest` calls.

    Returns:
        ``(mapped, unmapped)`` — mapped deduplicated by canonical name keeping
        first declaration, unmapped as deduplicated normalised token strings.
    """
    mapped: list[DeclaredTech] = []
    unmapped: list[str] = []
    seen_names: set[str] = set()
    seen_unmapped: set[str] = set()
    for tech in techs:
        if tech.category == UNKNOWN:
            if tech.name not in seen_unmapped:
                seen_unmapped.add(tech.name)
                unmapped.append(tech.name)
        elif tech.name not in seen_names:
            seen_names.add(tech.name)
            mapped.append(tech)
    return mapped, unmapped


# --------------------------------------------------------------------------
# Normalisation and lookup
# --------------------------------------------------------------------------
_NAME_RE = re.compile(r"^@?[a-z0-9][a-z0-9._+/@-]*")


def _normalise(token: str) -> str:
    """Normalise a dependency token to its alias-table key.

    Lowercases, maps ``_`` to ``-``, and strips quotes, extras (``[dev]``) and
    everything from the first version specifier onwards.
    """
    token = token.strip().strip("\"'").strip()
    token = token.split("[", 1)[0]
    token = token.lower().replace("_", "-")
    match = _NAME_RE.match(token)
    return match.group(0).rstrip(".-") if match else ""


def _lookup(key: str) -> tuple[str, str, tuple[str, ...]] | None:
    """Resolve a normalised token through the alias table, wildcards included."""
    entry = _EXACT_ALIASES.get(key)
    if entry:
        return entry
    for prefix, value in _PREFIX_ALIASES:
        if key.startswith(prefix):
            return value
    return None


def _tech(
    token: str,
    raw: str,
    source_file: str,
    default_category: str = UNKNOWN,
) -> DeclaredTech | None:
    """Build one :class:`DeclaredTech`, or None when the token is empty.

    Args:
        token: The dependency name to match against the alias table.
        raw: The declaration exactly as it appears in the file.
        source_file: Manifest path, recorded on the result.
        default_category: Category for a token with no alias-table entry.
            Left at ``UNKNOWN`` for dependency lists, where "unmapped" is a
            meaningful state Phase 10.c renders separately.
    """
    key = _normalise(token)
    if not key:
        return None
    entry = _lookup(key)
    if entry:
        name, category, domains = entry
    else:
        name, category, domains = key, default_category, ()
    return DeclaredTech(
        name=name,
        raw=raw.strip(),
        category=category,
        source_file=source_file,
        domains=domains,
    )


def _collect(
    pairs: list[tuple[str, str]], source_file: str
) -> list[DeclaredTech]:
    """Map ``(token, raw)`` pairs to results, dropping empties."""
    out = []
    for token, raw in pairs:
        tech = _tech(token, raw, source_file)
        if tech is not None:
            out.append(tech)
    return out


# --------------------------------------------------------------------------
# A minimal TOML scanner.
#
# ``tomllib`` is 3.11-only and this project is developed against a 3.10 venv,
# so rather than take a dependency for four dependency tables we scan the
# structure we actually need: section headers plus ``key = value`` entries,
# with values allowed to span lines. Anything it cannot make sense of simply
# yields no entries, which is the required best-effort behaviour anyway.
# --------------------------------------------------------------------------
_TOML_SECTION_RE = re.compile(r"^\s*\[{1,2}\s*([^\]]+?)\s*\]{1,2}\s*$")
_TOML_ENTRY_RE = re.compile(r"^\s*([A-Za-z0-9_.\"'-]+)\s*=\s*(.*)$", re.S)


def _strip_toml_comment(line: str) -> str:
    """Drop a trailing ``#`` comment, ignoring ``#`` inside quotes."""
    out, quote = [], ""
    for ch in line:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            break
        out.append(ch)
    return "".join(out)


def _toml_entries(content: str) -> list[tuple[str, str, str]]:
    """Scan TOML text into ``(section, key, value)`` triples.

    Section is dotted and unquoted (``"tool.poetry.dependencies"``); the root
    table is ``""``. Values are returned as raw TOML text with any multi-line
    array or inline table joined onto one line.
    """
    entries: list[tuple[str, str, str]] = []
    section = ""
    pending_key: str | None = None
    buffer = ""
    depth = 0
    for raw_line in content.splitlines():
        line = _strip_toml_comment(raw_line)
        if pending_key is not None:
            buffer += " " + line.strip()
            depth += line.count("[") + line.count("{")
            depth -= line.count("]") + line.count("}")
            if depth <= 0:
                entries.append((section, pending_key, buffer.strip()))
                pending_key, buffer, depth = None, "", 0
            continue
        header = _TOML_SECTION_RE.match(line)
        if header:
            section = header.group(1).replace('"', "").replace("'", "").strip()
            continue
        entry = _TOML_ENTRY_RE.match(line)
        if not entry:
            continue
        key = entry.group(1).strip().strip("\"'")
        value = entry.group(2).strip()
        depth = value.count("[") + value.count("{")
        depth -= value.count("]") + value.count("}")
        if depth > 0:
            pending_key, buffer = key, value
        else:
            entries.append((section, key, value))
    return entries


_TOML_STRING_RE = re.compile(r"\"([^\"]*)\"|'([^']*)'")


def _toml_strings(value: str) -> list[str]:
    """Return every quoted string in a TOML value, in order."""
    return [a or b for a, b in _TOML_STRING_RE.findall(value)]


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------
_EGG_RE = re.compile(r"#egg=([A-Za-z0-9._-]+)")
_DIRECT_REF_RE = re.compile(r"\s@\s")


def _requirement_line(line: str) -> tuple[str, str] | None:
    """Turn one ``requirements.txt`` line into a ``(token, raw)`` pair.

    Handles comments, ``-r``/``--index-url`` option lines, editable installs,
    environment markers, extras and PEP 508 direct references.
    """
    line = re.sub(r"(^|\s)#.*$", "", line).strip()
    if not line:
        return None
    if line.startswith(("-e", "--editable")):
        egg = _EGG_RE.search(line)
        # A bare ``-e .`` declares the repo itself, not a dependency.
        return (egg.group(1), line) if egg else None
    if line.startswith("-"):
        return None
    raw = line
    line = line.split(";", 1)[0].strip()  # environment marker
    line = _DIRECT_REF_RE.split(line, maxsplit=1)[0].strip()
    return (line, raw) if line else None


def _parse_requirements(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse a pip requirements file."""
    pairs = []
    for line in content.splitlines():
        pair = _requirement_line(line)
        if pair:
            pairs.append(pair)
    return _collect(pairs, source_file)


def _parse_pyproject(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse PEP 621 and poetry dependency tables from ``pyproject.toml``."""
    pairs: list[tuple[str, str]] = []
    for section, key, value in _toml_entries(content):
        if section == "project" and key == "dependencies":
            pairs += [(s, s) for s in _toml_strings(value)]
        elif section == "project.optional-dependencies":
            pairs += [(s, s) for s in _toml_strings(value)]
        elif section == "dependency-groups":
            pairs += [(s, s) for s in _toml_strings(value)]
        elif _is_poetry_deps(section):
            # Poetry declares one dependency per key; ``python`` is the
            # interpreter constraint, not a dependency.
            if key.lower() != "python":
                pairs.append((key, f"{key} {value}".strip()))
        elif _is_poetry_deps(section.rsplit(".", 1)[0]):
            # ``[tool.poetry.dependencies.foo]`` sub-table form.
            pairs.append((section.rsplit(".", 1)[1], section))
    return _collect(pairs, source_file)


def _is_poetry_deps(section: str) -> bool:
    """Report whether a TOML section holds poetry dependencies."""
    return section in ("tool.poetry.dependencies", "tool.poetry.dev-dependencies") or (
        section.startswith("tool.poetry.group.") and section.endswith(".dependencies")
    )


_INSTALL_REQUIRES_RE = re.compile(
    r"(?:install_requires|extras_require|tests_require)\s*=\s*([\[{].*?[\]}])", re.S
)


def _parse_setup_py(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``install_requires``/``extras_require`` out of a ``setup.py``.

    Regex rather than AST on purpose: the value is frequently a variable, a
    comprehension or a file read, and half an answer beats an exception.
    """
    pairs: list[tuple[str, str]] = []
    for body in _INSTALL_REQUIRES_RE.findall(content):
        if body.startswith("{"):
            # ``extras_require`` maps an extra *name* to a requirement list;
            # only the list holds dependencies.
            items = [
                item
                for group in re.findall(r"\[(.*?)\]", body, re.S)
                for item in _toml_strings(group)
            ]
        else:
            items = _toml_strings(body)
        for item in items:
            pair = _requirement_line(item)
            if pair:
                pairs.append(pair)
    return _collect(pairs, source_file)


def _parse_pipfile(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``[packages]`` / ``[dev-packages]`` from a Pipfile."""
    pairs = [
        (key, f"{key} {value}".strip())
        for section, key, value in _toml_entries(content)
        if section in ("packages", "dev-packages")
    ]
    return _collect(pairs, source_file)


def _parse_environment_yml(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse a conda ``environment.yml`` dependency list, pip sub-list included."""
    data = _safe_yaml(content)
    if not isinstance(data, dict):
        return []
    pairs: list[tuple[str, str]] = []

    def _add(items) -> None:
        for item in items or []:
            if isinstance(item, str):
                pairs.append((re.split(r"[=<>! ]", item, maxsplit=1)[0], item))
            elif isinstance(item, dict):
                for sub in item.values():
                    _add(sub)

    _add(data.get("dependencies"))
    return _collect(pairs, source_file)


# --------------------------------------------------------------------------
# JavaScript / PHP / Ruby
# --------------------------------------------------------------------------
def _parse_package_json(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``dependencies`` + ``devDependencies`` from a ``package.json``."""
    data = json.loads(content)
    if not isinstance(data, dict):
        return []
    pairs = []
    for field in ("dependencies", "devDependencies", "peerDependencies"):
        deps = data.get(field)
        if isinstance(deps, dict):
            pairs += [(name, f"{name}@{ver}") for name, ver in deps.items()]
    return _collect(pairs, source_file)


def _parse_composer_json(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``require`` + ``require-dev`` from a ``composer.json``."""
    data = json.loads(content)
    if not isinstance(data, dict):
        return []
    pairs = []
    for field in ("require", "require-dev"):
        deps = data.get(field)
        if isinstance(deps, dict):
            pairs += [
                (name.split("/")[-1], f"{name}:{ver}")
                for name, ver in deps.items()
                if name != "php"
            ]
    return _collect(pairs, source_file)


_GEM_RE = re.compile(r"^\s*gem\s+['\"]([^'\"]+)['\"]", re.M)


def _parse_gemfile(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``gem "x"`` declarations from a Gemfile."""
    return _collect(
        [(name, f'gem "{name}"') for name in _GEM_RE.findall(content)], source_file
    )


# --------------------------------------------------------------------------
# C / C++
# --------------------------------------------------------------------------
_FIND_PACKAGE_RE = re.compile(r"find_package\s*\(\s*([A-Za-z0-9_.+-]+)", re.I)
_LINK_LIBS_RE = re.compile(r"target_link_libraries\s*\(([^)]*)\)", re.I | re.S)
_CMAKE_KEYWORDS = {
    "private",
    "public",
    "interface",
    "required",
    "optional",
    "quiet",
    "config",
    "components",
    "exact",
    "link_libraries",
}


def _parse_cmake(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``find_package`` and ``target_link_libraries`` from CMake."""
    pairs = [(name, f"find_package({name})") for name in _FIND_PACKAGE_RE.findall(content)]
    for body in _LINK_LIBS_RE.findall(content):
        tokens = body.split()
        for token in tokens[1:]:  # tokens[0] is the target being linked
            if token.startswith("${") or token.lower() in _CMAKE_KEYWORDS:
                continue
            # ``Eigen3::Eigen`` — the namespace is the package.
            pairs.append((token.split("::")[0], token))
    return _collect(pairs, source_file)


_MAKE_LIB_RE = re.compile(r"-l([A-Za-z0-9_.+-]+)")
_MAKE_INCLUDE_RE = re.compile(r"-I\s*([^\s;'\"]+)")
_PKG_CONFIG_RE = re.compile(r"pkg-config[^\n`)]*?--(?:libs|cflags)\s+([^\n`)]+)")


def _parse_makefile(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse linker flags, include paths and pkg-config calls from a Makefile."""
    pairs = [(name, f"-l{name}") for name in _MAKE_LIB_RE.findall(content)]
    for path in _MAKE_INCLUDE_RE.findall(content):
        leaf = path.rstrip("/").rsplit("/", 1)[-1]
        if leaf and not leaf.startswith("$"):
            pairs.append((leaf, f"-I{path}"))
    for group in _PKG_CONFIG_RE.findall(content):
        for name in group.split():
            if not name.startswith("-"):
                pairs.append((name, f"pkg-config {name}"))
    return _collect(pairs, source_file)


def _parse_conanfile(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse the ``[requires]`` section of a ``conanfile.txt``."""
    pairs = []
    section = ""
    for line in content.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            section = line.strip("[]").strip().lower()
        elif section in ("requires", "build_requires", "tool_requires"):
            pairs.append((line.split("/", 1)[0], line))
    return _collect(pairs, source_file)


def _parse_vcpkg_json(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse the ``dependencies`` array of a ``vcpkg.json``."""
    data = json.loads(content)
    if not isinstance(data, dict):
        return []
    pairs = []
    for item in data.get("dependencies") or []:
        if isinstance(item, str):
            pairs.append((item, item))
        elif isinstance(item, dict) and item.get("name"):
            pairs.append((item["name"], item["name"]))
    return _collect(pairs, source_file)


# --------------------------------------------------------------------------
# JVM
# --------------------------------------------------------------------------
def _parse_pom_xml(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``<artifactId>`` values under ``<dependency>`` from a Maven POM.

    Only dependency artifacts are taken; the project's own ``<artifactId>`` is
    the repository itself and would be a self-referential "technology".
    """
    root = ET.fromstring(content)
    pairs = []
    for element in root.iter():
        if _xml_tag(element) != "dependency":
            continue
        group = artifact = ""
        for child in element:
            if _xml_tag(child) == "groupId":
                group = (child.text or "").strip()
            elif _xml_tag(child) == "artifactId":
                artifact = (child.text or "").strip()
        if artifact:
            pairs.append((artifact, f"{group}:{artifact}".strip(":")))
    return _collect(pairs, source_file)


def _xml_tag(element) -> str:
    """Return an element's tag with any XML namespace stripped."""
    return element.tag.rsplit("}", 1)[-1]


_GRADLE_RE = re.compile(
    r"(?:implementation|api|compileOnly|runtimeOnly|annotationProcessor|kapt"
    r"|testImplementation|testCompile|classpath)\s*\(?\s*['\"]([^'\"]+)['\"]"
)


def _parse_gradle(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``implementation "group:artifact:version"`` lines from Gradle."""
    pairs = []
    for coord in _GRADLE_RE.findall(content):
        parts = coord.split(":")
        pairs.append((parts[1] if len(parts) > 1 else parts[0], coord))
    return _collect(pairs, source_file)


# --------------------------------------------------------------------------
# Go / Rust
# --------------------------------------------------------------------------
_GO_VERSION_SUFFIX_RE = re.compile(r"^v\d+$")


def _parse_go_mod(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``require`` directives, both single-line and block form."""
    pairs = []
    in_block = False
    for line in content.splitlines():
        line = line.split("//", 1)[0].strip()
        if not line:
            continue
        if in_block:
            if line.startswith(")"):
                in_block = False
                continue
        elif line.startswith("require ("):
            in_block = True
            continue
        elif line.startswith("require "):
            line = line[len("require ") :].strip()
        else:
            continue
        module = line.split()[0]
        pairs.append((_go_module_name(module), line))
    return _collect(pairs, source_file)


def _go_module_name(module: str) -> str:
    """Reduce a Go module path to its package name (``.../gin/v2`` -> ``gin``)."""
    parts = [p for p in module.split("/") if p]
    if len(parts) > 1 and _GO_VERSION_SUFFIX_RE.match(parts[-1]):
        parts = parts[:-1]
    return parts[-1] if parts else module


def _parse_cargo_toml(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``[dependencies]`` and friends from a ``Cargo.toml``."""
    dep_sections = ("dependencies", "dev-dependencies", "build-dependencies")
    pairs = []
    for section, key, value in _toml_entries(content):
        if section in dep_sections:
            pairs.append((key, f"{key} = {value}".strip()))
        elif "." in section and section.rsplit(".", 1)[0].endswith(dep_sections):
            pairs.append((section.rsplit(".", 1)[1], section))
    return _collect(pairs, source_file)


# --------------------------------------------------------------------------
# Runtime / infrastructure
# --------------------------------------------------------------------------
def _image_name(image: str) -> str:
    """Reduce an image reference to its bare name (``ghcr.io/o/n:1`` -> ``n``)."""
    ref = image.split("@", 1)[0]
    ref = ref.rsplit("/", 1)[-1]
    return ref.split(":", 1)[0]


def _parse_dockerfile(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``FROM`` base images, skipping intra-file stage references."""
    pairs = []
    stages = set()
    for line in content.splitlines():
        match = re.match(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", line, re.I)
        if not match:
            continue
        image, stage = match.group(1), match.group(2)
        if stage:
            stages.add(stage.lower())
        if image.lower() in stages or image.lower() == "scratch":
            continue
        pairs.append((_image_name(image), image))
    return _collect(pairs, source_file)


def _parse_compose(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse service ``image:`` values from a docker-compose file."""
    data = _safe_yaml(content)
    if not isinstance(data, dict):
        return []
    services = data.get("services")
    if not isinstance(services, dict):
        return []
    pairs = []
    for service in services.values():
        if isinstance(service, dict) and isinstance(service.get("image"), str):
            image = service["image"]
            pairs.append((_image_name(image), image))
    return _collect(pairs, source_file)


def _parse_workflow(content: str, source_file: str) -> list[DeclaredTech]:
    """Parse ``uses:`` actions from a GitHub Actions workflow.

    An unrecognised action keeps its ``owner/name`` path as its name rather
    than a bare ``checkout``, which alone would say nothing; Phase 10.c can
    filter on ``source_file`` to keep CI noise out of the dependency line.
    """
    data = _safe_yaml(content)
    if not isinstance(data, dict):
        return []
    pairs: list[tuple[str, str]] = []

    def _walk(node) -> None:
        if isinstance(node, dict):
            uses = node.get("uses")
            if isinstance(uses, str):
                pairs.append((uses.split("@", 1)[0], uses))
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(data)
    return _collect(pairs, source_file)


def _safe_yaml(content: str):
    """Parse YAML, returning None instead of raising on malformed input."""
    try:
        return yaml.safe_load(content)
    except yaml.YAMLError:
        logger.debug("tech_manifest: YAML did not parse", exc_info=True)
        return None


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------
_BASENAME_PARSERS = {
    "build.gradle": _parse_gradle,
    "build.gradle.kts": _parse_gradle,
    "cargo.toml": _parse_cargo_toml,
    "cmakelists.txt": _parse_cmake,
    "composer.json": _parse_composer_json,
    "conanfile.txt": _parse_conanfile,
    "dockerfile": _parse_dockerfile,
    "environment.yaml": _parse_environment_yml,
    "environment.yml": _parse_environment_yml,
    "gemfile": _parse_gemfile,
    "gnumakefile": _parse_makefile,
    "go.mod": _parse_go_mod,
    "makefile": _parse_makefile,
    "package.json": _parse_package_json,
    "pipfile": _parse_pipfile,
    "pom.xml": _parse_pom_xml,
    "pyproject.toml": _parse_pyproject,
    "setup.py": _parse_setup_py,
    "vcpkg.json": _parse_vcpkg_json,
}


def _parser_for(path: str):
    """Return the parser for a repository path, or None if it is not a manifest."""
    normalised = path.strip().removeprefix("./").lower()
    if _WORKFLOW_RE.match(normalised):
        return _parse_workflow
    basename = normalised.rsplit("/", 1)[-1]
    if _REQUIREMENTS_RE.match(basename):
        return _parse_requirements
    if _COMPOSE_RE.match(basename):
        return _parse_compose
    return _BASENAME_PARSERS.get(basename)
