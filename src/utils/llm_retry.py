"""Exponential-backoff retry for transient LLM provider failures.

Scoped to the transport/provider layer only. Extraction requests structured
output with ``include_raw=True`` precisely so a malformed model response comes
back as *data* (a ``parsing_error`` in the returned dict) rather than an
exception — what actually raises out of ``llm.invoke()`` is a rate limit, a
timeout, a dropped connection, or a provider 5xx, all of which are worth
retrying before falling back to the coarser per-batch/per-repo resilience in
:mod:`src.agents.extraction`.

``LLM_PROVIDER`` is swapped per deployment (anthropic, openai, google, nvidia,
deepseek, openrouter, ...), each bringing its own SDK exception hierarchy.
Matching by class name and HTTP status code avoids importing every provider's
SDK just to catch its errors.
"""

import logging
import random
import time
from typing import Callable, TypeVar

from src import config

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RETRYABLE_EXCEPTION_NAMES = frozenset(
    {
        "RateLimitError",
        "APIConnectionError",
        "APITimeoutError",
        "InternalServerError",
        "ServiceUnavailableError",
        "Timeout",
        "TimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "ReadError",
        "RemoteProtocolError",
    }
)
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def is_retryable(exc: Exception) -> bool:
    """Whether `exc` looks like a transient provider/transport failure."""
    if type(exc).__name__ in _RETRYABLE_EXCEPTION_NAMES:
        return True
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status in _RETRYABLE_STATUS_CODES


def call_with_retry(fn: Callable[[], T], label: str) -> T:
    """Invoke `fn`, retrying transient failures with exponential backoff + jitter.

    Args:
        fn: Zero-arg callable performing one LLM call.
        label: Short identifier for log lines (e.g. the source id).

    Returns:
        Whatever `fn()` returns.

    Raises:
        Exception: the last failure, once retries are exhausted or the
            failure is not classified as retryable (see :func:`is_retryable`).
    """
    attempts = max(1, config.LLM_MAX_RETRIES + 1)
    delay = config.LLM_RETRY_BASE_DELAY_S
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — classified below, not swallowed
            last_exc = exc
            if attempt == attempts or not is_retryable(exc):
                raise
            sleep_s = min(delay, config.LLM_RETRY_MAX_DELAY_S) * (1 + random.random())
            logger.warning(
                "llm[%s]: attempt %d/%d failed (%s: %s), retrying in %.1fs",
                label,
                attempt,
                attempts,
                type(exc).__name__,
                exc,
                sleep_s,
            )
            time.sleep(sleep_s)
            delay *= 2
    raise last_exc or RuntimeError(f"llm[{label}]: retry loop exited with no result")
