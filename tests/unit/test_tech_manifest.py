"""Manifest parsing — pure and offline, every case driven from a fixture string."""

import pytest

from src.tools.tech_manifest import (
    FRAMEWORK,
    LANGUAGE,
    TOOL,
    UNKNOWN,
    is_manifest,
    manifest_filenames,
    parse_manifest,
    split_declared,
)


def names(techs) -> list[str]:
    return [t.name for t in techs]


def by_name(techs, name):
    return next(t for t in techs if t.name == name)


# ---------------------------------------------------------------- Python


def test_requirements_txt_handles_extras_markers_comments_and_includes():
    content = """
# runtime
fastapi>=0.115
uvicorn[standard]>=0.30
pydantic
torch==2.1.0 ; python_version >= "3.10"  # pinned
-r requirements-dev.txt
--index-url https://example.invalid/simple
-e .
-e git+https://github.com/psf/requests.git#egg=requests
langchain_core>=0.3
"""
    techs = parse_manifest("requirements.txt", content)

    assert names(techs) == [
        "FastAPI",
        "FastAPI",
        "Pydantic",
        "PyTorch",
        "requests",
        "LangChain",
    ]
    assert by_name(techs, "PyTorch").raw == 'torch==2.1.0 ; python_version >= "3.10"'
    assert by_name(techs, "Pydantic").source_file == "requirements.txt"
    # `-e .` is the repo itself, and `-r`/`--index-url` are options, not deps.
    assert all("requirements-dev" not in t.name for t in techs)


def test_requirements_variants_are_recognised_by_path():
    assert is_manifest("backend/requirements-dev.txt")
    assert is_manifest("requirements/prod.txt") is False
    assert names(parse_manifest("requirements-dev.txt", "pytest>=8.0\n")) == ["pytest"]


def test_pyproject_pep621_dependencies_and_optional_groups():
    content = """
[project]
name = "resume-builder"
requires-python = ">=3.11"
dependencies = [
    "langgraph>=0.2.0",   # the graph runtime
    "fastapi>=0.115",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "vitest"]
"""
    techs = parse_manifest("pyproject.toml", content)

    assert names(techs) == ["LangGraph", "FastAPI", "pytest", "Vitest"]
    assert by_name(techs, "LangGraph").raw == "langgraph>=0.2.0"


def test_pyproject_poetry_layout_skips_the_python_constraint():
    content = """
[tool.poetry]
name = "demo"

[tool.poetry.dependencies]
python = "^3.11"
django = "^5.0"
requests = { version = "^2.31", extras = ["socks"] }

[tool.poetry.group.dev.dependencies]
pytest = "^8.0"
"""
    techs = parse_manifest("pyproject.toml", content)

    assert names(techs) == ["Django", "requests", "pytest"]


def test_setup_py_install_requires():
    content = """
from setuptools import setup

setup(
    name="demo",
    install_requires=[
        "scikit-learn>=1.4",
        "pandas",
    ],
    extras_require={"gpu": ["torch"]},
)
"""
    assert names(parse_manifest("setup.py", content)) == [
        "scikit-learn",
        "pandas",
        "PyTorch",
    ]


def test_pipfile_and_environment_yml():
    pipfile = """
[packages]
flask = "*"
sqlalchemy = ">=2.0"

[dev-packages]
pytest = "*"
"""
    assert names(parse_manifest("Pipfile", pipfile)) == [
        "Flask",
        "SQLAlchemy",
        "pytest",
    ]

    env = """
name: demo
dependencies:
  - python=3.11
  - numpy
  - pip:
      - transformers==4.40
"""
    assert names(parse_manifest("environment.yml", env)) == [
        "Python",
        "NumPy",
        "Hugging Face Transformers",
    ]


# ------------------------------------------------------- JS / Ruby / PHP


def test_package_json_dependencies_and_dev_dependencies():
    content = """
{
  "name": "ui",
  "dependencies": {"react": "^18.2.0", "@aws-sdk/client-s3": "^3.0.0"},
  "devDependencies": {"vitest": "^1.6.0", "some-lint-plugin": "^1.0.0"}
}
"""
    techs = parse_manifest("frontend/package.json", content)

    assert names(techs) == ["React", "AWS SDK", "Vitest", "some-lint-plugin"]
    assert by_name(techs, "React").raw == "react@^18.2.0"
    assert by_name(techs, "React").source_file == "frontend/package.json"


def test_gemfile_and_composer_json():
    assert names(parse_manifest("Gemfile", 'source "x"\ngem "rails", "~> 7.1"\n')) == [
        "rails"
    ]
    composer = '{"require": {"php": ">=8.1", "laravel/framework": "^11.0"}}'
    assert names(parse_manifest("composer.json", composer)) == ["framework"]


# -------------------------------------------------------------- C / C++


def test_cmakelists_find_package_and_target_link_libraries():
    content = """
cmake_minimum_required(VERSION 3.20)
project(solver)
find_package(Eigen3 3.3 REQUIRED)
find_package(OpenCV REQUIRED)
target_link_libraries(solver PRIVATE Eigen3::Eigen ${EXTRA_LIBS} tbb)
"""
    techs = parse_manifest("CMakeLists.txt", content)

    # Eigen appears twice because it is declared twice; both raws are evidence,
    # and it is split_declared() that collapses names for rendering.
    assert names(techs) == ["Eigen", "OpenCV", "Eigen", "Intel TBB"]
    assert by_name(techs, "OpenCV").raw == "find_package(OpenCV)"
    assert [t.raw for t in techs if t.name == "Eigen"] == [
        "find_package(Eigen3)",
        "Eigen3::Eigen",
    ]


def test_makefile_link_flags_include_paths_and_pkg_config():
    content = """
CXXFLAGS += -I/usr/include/eigen3 -I$(SRC)
LDFLAGS  := -lboost_system -lpthread
LIBS     = $(shell pkg-config --libs opencv4)
"""
    techs = parse_manifest("Makefile", content)

    assert "Boost" in names(techs)  # -lboost_system, via the boost-* prefix
    assert "Eigen" in names(techs)  # -I/usr/include/eigen3
    assert "opencv4" in names(techs)  # pkg-config; unmapped but kept
    assert "pthread" in names(techs)


def test_conanfile_and_vcpkg():
    conan = "[requires]\nfmt/9.1.0\nboost/1.84.0\n\n[generators]\nCMakeDeps\n"
    assert names(parse_manifest("conanfile.txt", conan)) == ["fmt", "Boost"]

    vcpkg = '{"dependencies": ["opencv", {"name": "eigen3"}]}'
    assert names(parse_manifest("vcpkg.json", vcpkg)) == ["OpenCV", "Eigen"]


# ------------------------------------------------------------------ JVM


def test_pom_xml_takes_dependency_artifacts_only():
    content = """<?xml version="1.0"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <artifactId>my-service</artifactId>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-web</artifactId>
    </dependency>
    <dependency>
      <groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId>
      <scope>test</scope>
    </dependency>
  </dependencies>
</project>
"""
    techs = parse_manifest("pom.xml", content)

    # The project's own artifactId is the repository, not a technology.
    assert names(techs) == ["Spring Boot", "JUnit"]
    assert by_name(techs, "JUnit").raw == "org.junit.jupiter:junit-jupiter"


def test_build_gradle_coordinates():
    content = """
dependencies {
    implementation "org.springframework.boot:spring-boot-starter-web:3.2.0"
    testImplementation("org.junit.jupiter:junit-jupiter:5.10.0")
}
"""
    assert names(parse_manifest("build.gradle", content)) == ["Spring Boot", "JUnit"]


# ------------------------------------------------------------ Go / Rust


def test_go_mod_require_block_and_single_line():
    content = """
module github.com/me/svc

go 1.22

require (
	github.com/gin-gonic/gin v1.9.1
	google.golang.org/grpc v1.62.0 // indirect
)

require github.com/redis/go-redis/v9 v9.5.1
"""
    techs = parse_manifest("go.mod", content)

    assert names(techs) == ["Gin", "gRPC", "go-redis"]
    assert by_name(techs, "Gin").raw == "github.com/gin-gonic/gin v1.9.1"


def test_cargo_toml_dependency_tables():
    content = """
[package]
name = "engine"

[dependencies]
serde = { version = "1.0", features = ["derive"] }
tokio = "1"

[dependencies.reqwest]
version = "0.12"

[dev-dependencies]
criterion = "0.5"
"""
    assert names(parse_manifest("Cargo.toml", content)) == [
        "serde",
        "tokio",
        "reqwest",
        "criterion",
    ]


# --------------------------------------------------- Runtime / infra


def test_dockerfile_from_lines_skip_internal_stages():
    content = """
FROM python:3.11-slim AS base
RUN pip install -r requirements.txt
FROM base AS runtime
FROM ghcr.io/org/postgres:16
"""
    techs = parse_manifest("Dockerfile", content)

    assert names(techs) == ["Python", "PostgreSQL"]
    assert by_name(techs, "Python").category == LANGUAGE
    assert by_name(techs, "Python").raw == "python:3.11-slim"


def test_docker_compose_service_images():
    content = """
services:
  db:
    image: postgres:16
  cache:
    image: redis:7-alpine
  api:
    build: .
"""
    assert names(parse_manifest("docker-compose.prod.yml", content)) == [
        "PostgreSQL",
        "Redis",
    ]


def test_github_workflow_uses_actions():
    content = """
name: ci
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: docker/build-push-action@v5
"""
    techs = parse_manifest(".github/workflows/ci.yml", content)

    # An unmapped action keeps its full owner/name path — a bare "checkout"
    # would say nothing on its own.
    assert names(techs) == ["actions/checkout", "Docker"]
    assert by_name(techs, "Docker").raw == "docker/build-push-action@v5"


# ------------------------------------------------- Alias table + contract


@pytest.mark.parametrize(
    "declared,expected_name,expected_category,expected_domain",
    [
        ("langgraph>=0.2", "LangGraph", FRAMEWORK, "Agentic AI"),
        ("langchain-anthropic>=0.1", "LangChain", FRAMEWORK, "Agentic AI"),
        ("torch", "PyTorch", FRAMEWORK, "Deep Learning"),
        ("fastapi", "FastAPI", FRAMEWORK, "REST APIs"),
        ("chromadb", "Chroma", TOOL, "Vector search"),
    ],
)
def test_alias_table_maps_name_category_and_domains(
    declared, expected_name, expected_category, expected_domain
):
    tech = parse_manifest("requirements.txt", declared)[0]

    assert tech.name == expected_name
    assert tech.category == expected_category
    assert expected_domain in tech.domains
    assert tech.raw == declared  # the evidence the domain claim rests on


def test_normalisation_is_case_and_separator_insensitive():
    assert names(parse_manifest("requirements.txt", "SciKit_Learn==1.4\n")) == [
        "scikit-learn"
    ]


def test_unmapped_dependency_survives_verbatim():
    content = "tenacity>=8.2\norjson\nstructlog\nlanggraph\n"
    techs = parse_manifest("requirements.txt", content)
    mapped, unmapped = split_declared(techs)

    assert unmapped == ["tenacity", "orjson", "structlog"]
    assert names(mapped) == ["LangGraph"]
    assert by_name(techs, "tenacity").category == UNKNOWN
    assert by_name(techs, "tenacity").raw == "tenacity>=8.2"


def test_split_declared_deduplicates_across_files():
    techs = parse_manifest("requirements.txt", "langgraph\nuvicorn\n") + parse_manifest(
        "pyproject.toml", '[project]\ndependencies = ["langgraph>=0.2", "fastapi"]\n'
    )
    mapped, unmapped = split_declared(techs)

    assert names(mapped) == ["LangGraph", "FastAPI"]
    assert unmapped == []
    # First declaration wins, so the evidence points at the file it came from.
    assert mapped[0].source_file == "requirements.txt"


@pytest.mark.parametrize(
    "filename,content",
    [
        ("pyproject.toml", "[project\ndependencies = ["),
        ("package.json", "{not json,,,"),
        ("pom.xml", "<project><dependencies>"),
        ("composer.json", "[1, 2, 3]"),
        ("vcpkg.json", "null"),
        ("docker-compose.yml", "services: [:\n  - }{"),
        ("environment.yml", "\tdependencies:\n  - x: :"),
        (".github/workflows/ci.yml", "jobs: {{{"),
        ("Cargo.toml", ""),
    ],
)
def test_malformed_manifests_return_empty_and_never_raise(filename, content):
    assert parse_manifest(filename, content) == []


def test_unknown_file_is_not_a_manifest():
    assert is_manifest("src/main.py") is False
    assert parse_manifest("src/main.py", "import torch\n") == []


def test_manifest_filenames_are_lowercase_basenames_the_tree_walk_can_match():
    filenames = manifest_filenames()

    assert "pyproject.toml" in filenames
    assert "cmakelists.txt" in filenames
    assert all(name == name.lower() for name in filenames)
    assert all(is_manifest(name) for name in filenames)
