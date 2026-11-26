"""Unit tests for src/utils/llm_retry.py (PLAN.md Phase 9.b)."""

import pytest

from src import config
from src.utils import llm_retry


class RateLimitError(Exception):
    """Stands in for a provider SDK's rate-limit exception (matched by name)."""


class BadRequestError(Exception):
    """A non-transient failure — retrying it would never help."""


def _no_sleep(monkeypatch):
    monkeypatch.setattr(llm_retry.time, "sleep", lambda s: None)


def test_is_retryable_matches_known_transient_exception_names():
    assert llm_retry.is_retryable(RateLimitError("x")) is True
    assert llm_retry.is_retryable(TimeoutError("x")) is True


def test_is_retryable_matches_status_codes():
    class Boom(Exception):
        status_code = 503

    assert llm_retry.is_retryable(Boom()) is True


def test_is_retryable_matches_status_code_on_a_response_attribute():
    class Response:
        status_code = 429

    class Boom(Exception):
        response = Response()

    assert llm_retry.is_retryable(Boom()) is True


def test_is_retryable_rejects_unknown_errors():
    assert llm_retry.is_retryable(BadRequestError("bad params")) is False
    assert llm_retry.is_retryable(ValueError("no tool call")) is False


def test_call_with_retry_returns_on_first_success(monkeypatch):
    _no_sleep(monkeypatch)
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        return "ok"

    assert llm_retry.call_with_retry(fn, "src-1") == "ok"
    assert calls["n"] == 1


def test_call_with_retry_retries_transient_failures_then_succeeds(monkeypatch):
    _no_sleep(monkeypatch)
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 3)
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RateLimitError("try again")
        return "ok"

    assert llm_retry.call_with_retry(fn, "src-1") == "ok"
    assert calls["n"] == 3


def test_call_with_retry_gives_up_after_max_retries(monkeypatch):
    _no_sleep(monkeypatch)
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 2)
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        raise RateLimitError("still down")

    with pytest.raises(RateLimitError):
        llm_retry.call_with_retry(fn, "src-1")
    # 1 initial attempt + 2 retries
    assert calls["n"] == 3


def test_call_with_retry_does_not_retry_non_retryable_errors(monkeypatch):
    monkeypatch.setattr(
        llm_retry.time, "sleep", lambda s: pytest.fail("must not sleep/retry")
    )
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 5)
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        raise BadRequestError("bad params")

    with pytest.raises(BadRequestError):
        llm_retry.call_with_retry(fn, "src-1")
    assert calls["n"] == 1


def test_call_with_retry_backs_off_exponentially_and_caps_the_delay(monkeypatch):
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 2)
    monkeypatch.setattr(config, "LLM_RETRY_BASE_DELAY_S", 2)
    monkeypatch.setattr(config, "LLM_RETRY_MAX_DELAY_S", 5)
    monkeypatch.setattr(llm_retry.random, "random", lambda: 0.0)  # no jitter
    delays: list[float] = []
    monkeypatch.setattr(llm_retry.time, "sleep", lambda s: delays.append(s))

    def fn():
        raise RateLimitError("down")

    with pytest.raises(RateLimitError):
        llm_retry.call_with_retry(fn, "src-1")

    # base=2, doubling (2, 4) then capped at max=5 — with jitter forced to 0,
    # the sleep is exactly the pre-cap/post-cap delay each attempt.
    assert delays == [2, 4]
