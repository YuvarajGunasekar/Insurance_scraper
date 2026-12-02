"""Shared environment-reading helpers used across config, api, and db modules.

Extracted here so callers import from one place instead of reaching into
config.settings private functions (_get_int, _get_bool, _get_float).
"""

from __future__ import annotations

import os
from math import isfinite

from dotenv import dotenv_values

__all__ = [
    "get_env_str",
    "get_int",
    "get_bool",
    "get_float",
    "ConfigurationError",
]


class ConfigurationError(ValueError):
    """Raised when required environment configuration is missing or invalid."""


def get_env_str(
    name: str,
    default: str = "",
    *,
    env_file_values: dict[str, str | None] | None = None,
) -> str:
    """Return a stripped string from env, falling back to .env file values."""
    raw = os.getenv(name)
    if raw is not None and raw.strip():
        return raw.strip()
    if env_file_values is not None:
        file_val = env_file_values.get(name)
        if file_val is not None and str(file_val).strip():
            return str(file_val).strip()
    return default


def get_int(
    name: str,
    default: int,
    *,
    min_value: int | None = 1,
    max_value: int | None = None,
    env_file_values: dict[str, str | None] | None = None,
) -> int:
    """Read an integer setting from env / .env with optional bounds."""
    raw = get_env_str(name, str(default), env_file_values=env_file_values)
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, not {raw!r}.") from exc
    if min_value is not None and parsed < min_value:
        raise ConfigurationError(f"{name} must be >= {min_value}.")
    if max_value is not None and parsed > max_value:
        raise ConfigurationError(f"{name} must be <= {max_value}.")
    return parsed


def get_bool(
    name: str,
    default: bool,
    *,
    env_file_values: dict[str, str | None] | None = None,
) -> bool:
    """Read a boolean setting from env / .env."""
    value = os.getenv(name)
    if value is None and env_file_values is not None:
        value = env_file_values.get(name)
    if value is None or not str(value).strip():
        return default
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false, not {value!r}.")


def get_float(
    name: str,
    default: float,
    *,
    min_value: float = 0.0,
    max_value: float = 30.0,
    env_file_values: dict[str, str | None] | None = None,
) -> float:
    """Read a float setting from env / .env with optional bounds."""
    raw = get_env_str(name, str(default), env_file_values=env_file_values)
    try:
        parsed = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number, not {raw!r}.") from exc
    if not isfinite(parsed) or parsed < min_value or parsed > max_value:
        raise ConfigurationError(
            f"{name} must be between {min_value} and {max_value}."
        )
    return parsed
