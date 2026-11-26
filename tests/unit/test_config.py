"""Tests for configuration helpers and derived auth origin behavior."""

import importlib
import os
import re
from pathlib import Path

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


REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_KEY_RE = re.compile(r"^#?\s*([A-Z][A-Z0-9_]*)=", re.MULTILINE)
# Read by src/config.py but deliberately absent from .env.example: PORT is
# injected by cloud platforms (API_PORT wins over it), never set by hand.
_PLATFORM_INJECTED = {"PORT"}


def _config_env_keys() -> set[str]:
    """Every env var name src/config.py reads (getenv / environ[...] / _flag)."""
    source = (REPO_ROOT / "src" / "config.py").read_text()
    pattern = r"""(?:getenv|environ\[|_flag|_origins)\(?\s*["']([A-Z][A-Z0-9_]*)["']"""
    return set(re.findall(pattern, source))


def _env_example_keys() -> set[str]:
    """Every key listed in .env.example, set or commented out."""
    return set(_ENV_KEY_RE.findall((REPO_ROOT / ".env.example").read_text()))


def test_env_example_lists_every_key_config_reads():
    """.env.example is the single template; it must not drift from src/config.py."""
    missing = _config_env_keys() - _PLATFORM_INJECTED - _env_example_keys()
    assert not missing, f".env.example is missing keys read by src/config.py: {missing}"


def test_env_example_has_no_stale_app_keys():
    """Every key in .env.example is read by the app, compose, or the entrypoint."""
    deploy_only = {"IMAGE_REPO", "IMAGE_TAG", "HOST_UID", "HOST_GID"}
    stale = _env_example_keys() - _config_env_keys() - deploy_only
    assert not stale, f".env.example lists keys nothing reads: {stale}"


def test_env_example_drops_per_vendor_and_shell_only_keys():
    """ANTHROPIC_API_KEY is generalized by LLM_API_KEY; UI_PORT is a shell var."""
    keys = _env_example_keys()
    assert "ANTHROPIC_API_KEY" not in keys
    assert "UI_PORT" not in keys
    assert {"LLM_PROVIDER", "LLM_API_KEY", "SMTP_PASSWORD", "GITHUB_TOKEN"} <= keys


def test_llm_api_key_does_not_fall_back_to_anthropic_key(monkeypatch):
    """Only LLM_API_KEY supplies the provider key — no per-vendor fallback."""
    import dotenv

    import src.config as config_module

    # Keep the developer's real .env out of the reload.
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-ignored")
    try:
        importlib.reload(config_module)
        assert config_module.LLM_API_KEY is None
        assert not hasattr(config_module, "ANTHROPIC_API_KEY")

        monkeypatch.setenv("LLM_API_KEY", "sk-generic")
        importlib.reload(config_module)
        assert config_module.LLM_API_KEY == "sk-generic"
    finally:
        monkeypatch.undo()
        importlib.reload(config_module)
