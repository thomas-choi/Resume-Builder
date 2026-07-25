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
