"""Helpers for classifying transient errors and executing bounded backoff."""

from __future__ import annotations

import logging
import time

from playwright.sync_api import Error as PlaywrightError

TRANSIENT_ERROR_MARKERS = (
    "net::err_",
    "err_connection",
    "connection reset",
    "connection refused",
    "temporarily unavailable",
    "timed out",
)


def is_transient_network_error(error: PlaywrightError) -> bool:
    """Return true only for errors commonly caused by temporary network faults."""
    message = str(error).lower()
    return any(marker in message for marker in TRANSIENT_ERROR_MARKERS)


def compute_backoff_delay(
    attempt: int, backoff_seconds: float, *, max_delay: float = 30.0
) -> float:
    """Compute bounded exponential backoff delay for retry attempt >= 1."""
    if backoff_seconds <= 0:
        return 0.0
    return min(backoff_seconds * (2 ** max(0, attempt - 1)), max_delay)


def wait_before_retry(
    logger: logging.Logger,
    *,
    operation: str,
    url: str,
    attempt: int,
    max_attempts: int,
    backoff_seconds: float,
    error: Exception,
    file_name: str | None = None,
    max_delay: float = 30.0,
) -> None:
    """Log a retry warning and sleep for the computed exponential backoff."""
    delay = compute_backoff_delay(attempt, backoff_seconds, max_delay=max_delay)
    if file_name:
        logger.warning(
            "Retrying file fetch | operation=%s | url=%s | file=%s | "
            "next_attempt=%d/%d | delay_seconds=%.2f | error=%s",
            operation,
            url,
            file_name,
            attempt + 1,
            max_attempts,
            delay,
            error,
        )
    else:
        logger.warning(
            "Retrying temporary failure | operation=%s | "
            "url=%s | next_attempt=%d/%d | delay_seconds=%.2f | error=%s",
            operation,
            url,
            attempt + 1,
            max_attempts,
            delay,
            error,
        )
    if delay:
        time.sleep(delay)
