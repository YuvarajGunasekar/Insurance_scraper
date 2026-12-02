"""Scraper adapter, URL allowlist validation, auth/PII helpers, and API logging."""

from __future__ import annotations

__all__ = [
    "get_api_logger",
    "verify_api_auth",
    "mask_pii_fields",
    "validate_target_url",
    "parse_allowed_hosts",
    "load_scraper_callable",
    "run_scraper",
    "get_scrape_website_url",
    "get_env_username",
    "credential_fingerprint",
    "scraper_is_configured",
    "allowed_hosts_are_configured",
    "ScraperNotConfiguredError",
    "ScraperConfigurationError",
    "TargetNotAllowedError",
]

import asyncio
import hashlib
import hmac
import importlib
import inspect
import ipaddress
import logging
import os
import sys
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from secrets import token_bytes
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

from dotenv import dotenv_values
from fastapi import Header, HTTPException, status

from utils.artifacts import mask_sensitive, redact_secrets

_ORIGINAL_DOTENV_VALUES = dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"
LOGGER_NAME = "scrape_api"
_DEDUPE_SALT = token_bytes(32)

_DOTENV_LOCK = Lock()
_DOTENV_CACHE_MTIME: float | None = None
_DOTENV_CACHE_DATA: dict[str, str | None] = {}

# Shared log formatter — created once, reused by every handler.
_LOG_FORMATTER = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

_PII_MASK_TAIL_MAP: dict[str, int] = {
    "cust_pan": 2,
    "pan": 2,
    "cust_aadhar": 4,
    "aadhar": 4,
    "cust_mobile": 2,
    "addr_mobile": 2,
    "comm_mobile": 2,
    "mobile": 2,
    "cust_email": 0,
    "addr_email": 0,
    "comm_email": 0,
    "email": 0,
}


class ScraperNotConfiguredError(RuntimeError):
    """Raised when no scraping callable has been configured."""


class ScraperConfigurationError(RuntimeError):
    """Raised when the scraper import path is invalid or cannot be loaded."""


class TargetNotAllowedError(ValueError):
    """Raised when a requested URL is outside the configured host allowlist."""


# ---------------------------------------------------------------------------
# .env helpers
# ---------------------------------------------------------------------------

def _read_env_file_cached() -> dict[str, str | None]:
    """Return .env key-value pairs, re-reading only when the file has changed."""
    global _DOTENV_CACHE_MTIME, _DOTENV_CACHE_DATA
    if dotenv_values is not _ORIGINAL_DOTENV_VALUES:
        return dotenv_values(ENV_FILE)
    with _DOTENV_LOCK:
        try:
            mtime = ENV_FILE.stat().st_mtime
        except OSError:
            _DOTENV_CACHE_MTIME = None
            _DOTENV_CACHE_DATA = {}
            return {}
        if _DOTENV_CACHE_MTIME != mtime:
            _DOTENV_CACHE_DATA = dotenv_values(ENV_FILE)
            _DOTENV_CACHE_MTIME = mtime
        return _DOTENV_CACHE_DATA


def _config_value(name: str) -> str:
    """Read a setting from the process environment, falling back to .env."""
    value = os.getenv(name)
    if value is not None:
        return value.strip()
    return (_read_env_file_cached().get(name) or "").strip()


def _int_config(name: str, default: int, *, min_value: int = 1) -> int:
    raw = _config_value(name)
    if not raw:
        return default
    try:
        parsed = int(raw)
        return parsed if parsed >= min_value else default
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def get_api_logger() -> logging.Logger:
    """Return the scrape_api logger, adding file + console handlers on first call."""
    logger = logging.getLogger(LOGGER_NAME)
    if getattr(logger, "_api_configured", False):
        return logger

    level_name = (_config_value("LOG_LEVEL") or "INFO").upper()
    log_level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(log_level)
    logger.propagate = False

    log_dir_raw = _config_value("LOGS_DIR") or "logs"
    log_directory = Path(log_dir_raw)
    if not log_directory.is_absolute():
        log_directory = PROJECT_ROOT / log_directory
    log_directory.mkdir(parents=True, exist_ok=True)

    file_handler = RotatingFileHandler(
        log_directory / "api.log",
        maxBytes=_int_config("LOG_MAX_BYTES", 2_000_000, min_value=1024),
        backupCount=_int_config("LOG_BACKUP_COUNT", 3, min_value=1),
        encoding="utf-8",
    )
    file_handler.setFormatter(_LOG_FORMATTER)
    file_handler.setLevel(log_level)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(_LOG_FORMATTER)
    console_handler.setLevel(log_level)
    logger.addHandler(console_handler)

    logger._api_configured = True  # type: ignore[attr-defined]
    return logger


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def verify_api_auth(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """Enforce API token auth whenever API_AUTH_TOKEN is configured."""
    expected = _config_value("API_AUTH_TOKEN")
    if not expected:
        return
    candidate = (x_api_key or "").strip()
    if not candidate and authorization:
        scheme, _, token = authorization.strip().partition(" ")
        if scheme.lower() == "bearer":
            candidate = token.strip()
    if not candidate or not hmac.compare_digest(candidate, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# PII masking
# ---------------------------------------------------------------------------

def _should_mask_api_pii() -> bool:
    raw = _config_value("MASK_API_PII").lower()
    # Default ON; only disable when explicitly set to a falsy value.
    return raw not in {"0", "false", "no", "off"}


def _mask_email(value: str) -> str:
    local, sep, domain = value.partition("@")
    if not sep:
        return mask_sensitive(value, visible_tail=2)
    return f"{mask_sensitive(local, visible_tail=1)}@{domain}"


def mask_pii_fields(payload: Any) -> Any:
    """Recursively mask sensitive PII fields in API response dicts when enabled."""
    if not _should_mask_api_pii():
        return payload
    if isinstance(payload, list):
        return [mask_pii_fields(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    masked: dict[str, Any] = {}
    for key, val in payload.items():
        if isinstance(val, dict):
            masked[key] = mask_pii_fields(val)
        elif isinstance(val, str) and val.strip() and key in _PII_MASK_TAIL_MAP:
            masked[key] = (
                _mask_email(val.strip()) if "email" in key
                else mask_sensitive(val, visible_tail=_PII_MASK_TAIL_MAP[key])
            )
        else:
            masked[key] = val
    return masked


# ---------------------------------------------------------------------------
# Host / URL helpers
# ---------------------------------------------------------------------------

def scraper_is_configured() -> bool:
    return bool(_config_value("SCRAPER_CALLABLE"))


def allowed_hosts_are_configured() -> bool:
    return bool(_allowed_hosts())


def parse_allowed_hosts(raw: str | None) -> set[str]:
    """Parse a comma-separated host allowlist into a normalised set."""
    if not raw:
        return set()
    return {h.strip().rstrip(".").lower() for h in str(raw).split(",") if h.strip()}


def _allowed_hosts() -> set[str]:
    return parse_allowed_hosts(_config_value("API_ALLOWED_HOSTS"))


def get_env_username() -> str:
    """Read portal username from .env, ignoring the Windows OS USERNAME variable."""
    file_val = (_read_env_file_cached().get("USERNAME") or "").strip()
    return file_val or os.getenv("PORTAL_USERNAME", "").strip()


def get_scrape_website_url(db_config: dict[str, Any] | None = None) -> str:
    """Return the scrape target URL from DB config or BASE_URL in .env."""
    if db_config and str(db_config.get("website_url") or "").strip():
        return str(db_config["website_url"]).strip()
    url = _config_value("BASE_URL")
    if not url:
        raise ScraperNotConfiguredError(
            "BASE_URL is required. Set it in DB (automation_config) or .env."
        )
    return url


def validate_target_url(
    website_url: str, *, extra_allowed_hosts: Iterable[str] = ()
) -> str:
    """Require HTTPS, a configured host allowlist, and no private/embedded credentials."""
    parsed = urlsplit(website_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise TargetNotAllowedError("website_url must use HTTPS and include a hostname.")
    if parsed.username or parsed.password:
        raise TargetNotAllowedError("website_url must not contain embedded credentials.")

    host = parsed.hostname.rstrip(".").lower()
    try:
        addr = ipaddress.ip_address(host)
        if not addr.is_global:
            raise TargetNotAllowedError("Private or non-public IP addresses are not allowed.")
    except ValueError:
        pass  # It's a hostname, not an IP — skip the IP check.

    allowed = _allowed_hosts() | {
        h.strip().rstrip(".").lower() for h in extra_allowed_hosts if str(h).strip()
    }
    if not allowed:
        raise ScraperNotConfiguredError(
            "Set API_ALLOWED_HOSTS or configure allowed_hosts in DB automation_config."
        )
    if host not in allowed:
        raise TargetNotAllowedError(f"Hostname '{host}' is not in the allowed hosts list.")
    return website_url


# ---------------------------------------------------------------------------
# Scraper loading & invocation
# ---------------------------------------------------------------------------

def load_scraper_callable(import_path_override: str | None = None):
    """Load a callable configured as 'package.module:function_name'."""
    import_path = (import_path_override or "").strip() or _config_value("SCRAPER_CALLABLE")
    if not import_path:
        raise ScraperNotConfiguredError(
            "No scraper entry point configured. "
            "Set SCRAPER_CALLABLE=package.module:function_name in DB or .env."
        )
    module_name, sep, function_name = import_path.partition(":")
    if not sep or not module_name or not function_name:
        raise ScraperConfigurationError(
            "SCRAPER_CALLABLE must use the format package.module:function_name."
        )
    try:
        scraper = getattr(importlib.import_module(module_name), function_name)
    except (ImportError, AttributeError) as exc:
        raise ScraperConfigurationError(
            f"Could not load scraper callable '{import_path}': {exc}"
        ) from exc
    if not callable(scraper):
        raise ScraperConfigurationError(f"'{import_path}' is not callable.")
    return scraper


def run_scraper(
    scraper,
    website_url: str,
    username: str,
    password: str,
    scrape_type: str,
    **kwargs: Any,
) -> str:
    """Invoke the configured scraper and return a summary string."""
    logger = get_api_logger()
    logger.info("Scraper started | url=%s | type=%s", website_url, scrape_type)
    try:
        sig = inspect.signature(scraper)
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        accepted = {k: v for k, v in kwargs.items() if has_var_kw or k in sig.parameters}
        result = scraper(
            website_url=website_url,
            username=username,
            password=password,
            scrape_type=scrape_type,
            **accepted,
        )
        if inspect.isawaitable(result):
            result = asyncio.run(result)
    except Exception as exc:
        safe = redact_secrets(str(exc), username, password)
        logger.error("Scraper failed | url=%s | error=%s", website_url, safe)
        raise RuntimeError(safe) from None
    return f"Scraper returned {type(result).__name__}."


def credential_fingerprint(username: str, password: str) -> str:
    """Return an ephemeral HMAC digest for safe task deduplication (never logged)."""
    return hmac.new(
        _DEDUPE_SALT,
        f"{username}\0{password}".encode(),
        hashlib.sha256,
    ).hexdigest()
