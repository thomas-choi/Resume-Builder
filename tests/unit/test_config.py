"""Tests for configuration helpers and derived auth origin behavior."""

import importlib
import os

import pytest


def test_auth_allowed_origins_defaults_include_local_aliases(monkeypatch):
    """When the app is configured for localhost, both localhost and 127.0.0.1 are allowed."""
    import src.config as config_module

    original_env = os.environ.copy()
    try:
        monkeypatch.delenv("AUTH_ALLOWED_ORIGINS", raising=False)
        monkeypatch.setenv("PUBLIC_HOST", "localhost")
        monkeypatch.setenv("PUBLIC_SCHEME", "http")
        monkeypatch.setenv("API_PORT", "8000")
        importlib.reload(config_module)

        assert "http://localhost:8000" in config_module.AUTH_ALLOWED_ORIGINS
        assert "http://127.0.0.1:8000" in config_module.AUTH_ALLOWED_ORIGINS
        assert config_module.AUTH_ALLOWED_ORIGINS == frozenset(
            {"http://localhost:8000", "http://127.0.0.1:8000"}
        )
    finally:
        os.environ.clear()
        os.environ.update(original_env)
        importlib.reload(config_module)


@pytest.fixture
def reloaded_config(monkeypatch):
    """Reload src.config with a controlled environment and no .env fallback.

    ``load_dotenv`` is stubbed out because the developer's own ``.env`` sets
    several of these keys, and a test of a *default* has to see the key absent.
    """
    import src.config as config_module

    original_env = os.environ.copy()

    def _reload(**env):
        monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: True)
        for key in (
            "GITHUB_ANALYZE_DEPTH",
            "GITHUB_MAX_ANALYZED_REPOS",
            "GITHUB_MAX_MANIFESTS_PER_REPO",
            "GITHUB_LOC_MODE",
            "GITHUB_REPOS_PER_EXTRACTION",
            "LLM_TEMPERATURE",
            "EXTRACTION_TEMPERATURE",
            "SYNTHESIS_TEMPERATURE",
            "TAILORING_TEMPERATURE",
            "VALIDATION_TEMPERATURE",
            "COVER_LETTER_TEMPERATURE",
            "REVIEW_TEMPERATURE",
            "EXTRACTION_MAX_ATTEMPTS",
        ):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        importlib.reload(config_module)
        return config_module

    try:
        yield _reload
    finally:
        os.environ.clear()
        os.environ.update(original_env)
        importlib.reload(config_module)


def test_phase_10_analysis_defaults(reloaded_config):
    config_module = reloaded_config()

    assert config_module.GITHUB_ANALYZE_DEPTH == "standard"
    assert config_module.GITHUB_MAX_ANALYZED_REPOS == 25
    assert config_module.GITHUB_MAX_MANIFESTS_PER_REPO == 4
    assert config_module.GITHUB_LOC_MODE == "estimate"


@pytest.mark.parametrize(
    "value,expected", [("off", "off"), ("DEEP", "deep"), ("nonsense", "standard")]
)
def test_analyze_depth_is_validated(reloaded_config, value, expected):
    assert reloaded_config(GITHUB_ANALYZE_DEPTH=value).GITHUB_ANALYZE_DEPTH == expected


def test_loc_mode_falls_back_to_estimate_for_unknown_values(reloaded_config):
    # `exact` (tarball download) is specified but not implemented, so it must
    # not silently behave as if it were.
    assert reloaded_config(GITHUB_LOC_MODE="exact").GITHUB_LOC_MODE == "estimate"
    assert reloaded_config(GITHUB_LOC_MODE="off").GITHUB_LOC_MODE == "off"


def test_stage_temperatures_default_to_the_global_setting(reloaded_config):
    """No per-stage value set: every stage behaves exactly as it did before."""
    unset = reloaded_config()
    assert unset.LLM_TEMPERATURE is None
    assert unset.EXTRACTION_TEMPERATURE is None
    assert unset.TAILORING_TEMPERATURE is None

    shared = reloaded_config(LLM_TEMPERATURE="0.9")
    assert shared.EXTRACTION_TEMPERATURE == 0.9
    assert shared.VALIDATION_TEMPERATURE == 0.9
    assert shared.REVIEW_TEMPERATURE == 0.9


def test_a_stage_temperature_overrides_the_global(reloaded_config):
    """Extraction can be made deterministic without cooling the writing stages."""
    config_module = reloaded_config(LLM_TEMPERATURE="0.9", EXTRACTION_TEMPERATURE="0")

    assert config_module.EXTRACTION_TEMPERATURE == 0.0
    assert config_module.TAILORING_TEMPERATURE == 0.9


def test_cover_letter_and_review_inherit_their_tier(reloaded_config):
    """Same reasoning as the model tiering: same task, same default."""
    config_module = reloaded_config(
        TAILORING_TEMPERATURE="0.7", VALIDATION_TEMPERATURE="0.1"
    )

    assert config_module.COVER_LETTER_TEMPERATURE == 0.7
    assert config_module.REVIEW_TEMPERATURE == 0.1
    # An explicit value still wins over the inherited tier.
    assert (
        reloaded_config(
            TAILORING_TEMPERATURE="0.7", COVER_LETTER_TEMPERATURE="0.4"
        ).COVER_LETTER_TEMPERATURE
        == 0.4
    )


def test_extraction_attempts_are_at_least_one(reloaded_config):
    assert reloaded_config().EXTRACTION_MAX_ATTEMPTS == 3
    assert reloaded_config(EXTRACTION_MAX_ATTEMPTS="5").EXTRACTION_MAX_ATTEMPTS == 5
    # A zero/negative budget would skip the call entirely.
    assert reloaded_config(EXTRACTION_MAX_ATTEMPTS="0").EXTRACTION_MAX_ATTEMPTS == 1


def test_extraction_batch_shrinks_when_analysis_is_on(reloaded_config):
    """Phase 10 adds ~12-18 lines per repo, which the batch size must absorb."""
    assert reloaded_config(GITHUB_ANALYZE_DEPTH="off").GITHUB_REPOS_PER_EXTRACTION == 10
    assert (
        reloaded_config(GITHUB_ANALYZE_DEPTH="standard").GITHUB_REPOS_PER_EXTRACTION == 6
    )
    # An explicit value always wins over the analysis-derived default.
    assert (
        reloaded_config(
            GITHUB_ANALYZE_DEPTH="deep", GITHUB_REPOS_PER_EXTRACTION="9"
        ).GITHUB_REPOS_PER_EXTRACTION
        == 9
    )
