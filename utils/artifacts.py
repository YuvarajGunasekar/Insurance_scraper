"""Shared screenshot capture and sensitive-value masking utilities."""

from __future__ import annotations

__all__ = [
    "capture_screenshot",
    "mask_sensitive",
    "redact_secrets",
]

import logging
from datetime import datetime
from pathlib import Path
from typing import Any


def mask_sensitive(value: str | None, *, visible_tail: int = 2) -> str:
    """Return a masked representation for PII / identifiers before logging."""
    if not value:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if visible_tail <= 0 or len(text) <= visible_tail:
        return "*" * len(text)
    return ("*" * (len(text) - visible_tail)) + text[-visible_tail:]


def redact_secrets(message: str, *secrets: str) -> str:
    """Replace every occurrence of each secret string with '[REDACTED]'."""
    result = message
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    return result


def capture_screenshot(
    page: Any,
    screenshots_directory: Path,
    label: str,
    logger: logging.Logger | None = None,
    *,
    full_page: bool = True,
    timeout_ms: int | None = None,
    fallback_viewport: bool = False,
    log_success: bool = True,
    operation: str = "capture_screenshot",
    context_url: str | None = None,
    extra_file_name: str | None = None,
) -> Path | None:
    """Capture a screenshot with graceful error handling and optional logging."""
    screenshots_directory = Path(screenshots_directory)
    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    screenshot_path = screenshots_directory / f"{label}-{timestamp}.png"
    page_url = context_url if context_url is not None else getattr(page, "url", "unknown")
    log_file = extra_file_name or screenshot_path.name

    def _take(use_full_page: bool) -> None:
        kwargs: dict[str, Any] = {"path": str(screenshot_path), "full_page": use_full_page}
        if timeout_ms is not None:
            kwargs["timeout"] = timeout_ms
        page.screenshot(**kwargs)

    def _warn_failed() -> None:
        if logger:
            logger.warning(
                "Screenshot capture failed | operation=%s | url=%s | file=%s",
                operation,
                page_url,
                log_file,
            )

    try:
        screenshots_directory.mkdir(parents=True, exist_ok=True)
        _take(full_page)
    except Exception:
        if fallback_viewport and full_page:
            try:
                _take(False)
            except Exception:
                _warn_failed()
                return None
        else:
            if logger:
                logger.exception(
                    "Screenshot capture failed | operation=%s | url=%s | file=%s",
                    operation,
                    page_url,
                    log_file,
                )
            return None

    if logger and log_success:
        logger.info(
            "Screenshot captured | operation=%s | url=%s | file=%s",
            operation,
            page_url,
            log_file,
        )
    return screenshot_path
